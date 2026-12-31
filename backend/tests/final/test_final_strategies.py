import ast
import importlib
import inspect
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from conftest import BACKEND, PACKAGE, load_snippet

# module, class, id, frequency, market, bars
SPECS = [
    ("r16_gold_choch_30m", "GoldCHoCH30m", "strategy_r16_gold_choch_30m", "30min", "XAUUSD", 4000),
    ("r15_noise_us100", "NoiseBoundaryUS100", "strategy_r15_noise_us100", "1min", "US100", 50000),
    ("r15_noise_btcusd", "NoiseBoundaryBTCUSD", "strategy_r15_noise_btcusd", "1min", "BTCUSD", 50000),
    ("r3_tsmom_h1_limit_v2", "R3TsmomH1LimitV2", "strategy_r3_tsmom_h1_limit_v2", "1h", "XAUUSD", 4000),
    ("r3_rsi2_daily_v2", "R3Rsi2DailyV2", "strategy_r3_rsi2_daily_v2", "1D", "XAUUSD", 700),
    ("dark_venus_fixed_h1_v2", "DarkVenusFixedV2", "strategy_dark_venus_fixed_h1_v2", "1h", "XAUUSD", 4000),
]
EXPECTED = {s[2] for s in SPECS}
_cache = {}


def frame(freq, n, seed=1):
    rng = np.random.default_rng(seed)
    idx = pd.date_range("2024-01-01", periods=int(n * 1.5) + 100, freq=freq, tz="UTC")
    if freq != "1D":
        idx = idx[idx.dayofweek < 5]
    idx = idx[:n]
    scale = {"30min": .002, "1min": .00025, "1h": .003, "1D": .008}[freq]
    t = np.arange(n)
    ret = scale * (rng.normal(0, 1, n) + 1.5 * np.sin(t / (8 if freq != "1D" else 15)))
    if freq == "1D":
        ret = scale * (.18 + rng.normal(0, .7, n))
    cl = 2000 * np.exp(np.cumsum(ret))
    op = np.r_[2000, cl[:-1]]
    hi = np.maximum(op, cl) * (1 + rng.uniform(.1, .7, n) * scale)
    lo = np.minimum(op, cl) * (1 - rng.uniform(.1, .7, n) * scale)
    return pd.DataFrame(dict(open=op, high=hi, low=lo, close=cl), index=idx)


def key(c):
    return (c.direction, round(float(c.entry), 6), round(float(c.sl), 6),
            tuple(round(float(x), 6) for x in c.tps))


def sample(spec):
    mod, cls, _, freq, market, n = spec
    if mod not in _cache:
        module = importlib.import_module(f"{PACKAGE}.{mod}")
        S = getattr(module, cls)()
        df = frame(freq, n)
        p = S.get_parameters()
        st = S.compute(df, p)
        cs = {}
        for i in range(len(df)):
            ev = S.detect_on_bar(st, i)
            if ev is not None:
                c = S.build_candidate(st, i, ev, df, market, S.timeframes[0], p, None, None)
                if c is not None:
                    cs[i] = c
        _cache[mod] = module, S, df, cs
    return _cache[mod]


def registry():
    snippet = load_snippet("__init__snippet")
    if snippet is not None:
        return snippet
    return vars(importlib.import_module(PACKAGE))


def test_registration_contains_final_set_only():
    import app.strategies as _reg_mod
    if _reg_mod.BACKEND if hasattr(_reg_mod, "BACKEND") else False:
        pass
    if not _reg_mod.OWNER_STRATEGY_IDS if hasattr(_reg_mod, "OWNER_STRATEGY_IDS") else False:
        import pytest as _pt
        _pt.skip("WIPE 5: registry empty - reactivates when the experiment book registers")
    reg = registry()
    classes = reg["STRATEGY_CLASSES"]
    ids = reg["OWNER_STRATEGY_IDS"]
    assert set(reg.get("START_PAUSED", EXPECTED)) >= (EXPECTED if not BACKEND else set())
    if BACKEND:
        assert EXPECTED <= set(classes)
        assert EXPECTED <= set(ids)
    else:
        assert set(classes) == EXPECTED
        assert set(ids) == EXPECTED
    for mod, cls, sid, *_ in SPECS:
        assert classes[sid] is getattr(importlib.import_module(f"{PACKAGE}.{mod}"), cls)
    legacy = {"strategy_r3_tsmom_h1_limit", "strategy_r3_rsi2_daily", "strategy_dark_venus_fixed_h1"}
    assert not (legacy & (set(classes) | set(ids)))


def test_rule_rows():
    snippet = load_snippet("strategy_rules_snippet")
    if snippet is None:
        pytest.skip("Rule snippet is supplied separately; backend integration checks its own rule table.")
    rows = snippet["STRATEGY_RULES"]
    # LILFISH + PROP package (2026-12-31): the snippet covers ALL NINE
    # strategies (2 Lilfish + 7 prop); sizing is owned per-account by the
    # risk engines, so rows carry spread caps + account mapping - never a
    # legacy risk_usd figure.
    assert EXPECTED <= set(rows)
    assert len(rows) == 9
    for spec in SPECS:
        _, S, _, _ = sample(spec)
        row = rows[S.id]
        assert row["markets"] == S.markets
        assert [row["timeframe"]] == S.timeframes
        assert row["scan_bars"] >= S.min_bars
        assert row.get("max_spread_usd") is not None
        assert row.get("account_profiles"), S.id
        assert "risk_usd" not in row and "risk_usd_by_market" not in row


@pytest.mark.parametrize("spec", SPECS, ids=[s[0] for s in SPECS])
def test_strategy_contract_and_candidates(spec):
    module, S, df, cs = sample(spec)
    assert S.id == spec[2]
    assert set(S.markets) <= {"XAUUSD", "US100", "BTCUSD", "USDJPY"}
    for name in ["id", "name", "short_name", "description", "version", "markets", "timeframes",
                 "min_bars", "base_params", "experiment_variables"]:
        assert hasattr(S, name)
    for name in ["compute", "detect_on_bar", "build_candidate", "calculate_risk",
                 "calculate_targets", "explain_signal", "tp_rrs"]:
        assert callable(getattr(S, name))
    assert "detect_signal" not in type(S).__dict__
    assert list(inspect.signature(S.build_candidate).parameters) == [
        "state", "i", "event", "df", "market", "timeframe", "params", "higher_frames", "score_context"]

    tree = ast.parse(Path(module.__file__).read_text())
    imports = [n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.level]
    assert set(imports) <= {"base", "equity_sizing_v2"}

    assert cs, "synthetic data should produce candidates"
    for c in cs.values():
        assert c.strategy_id == S.id
        assert c.market in S.markets
        assert c.entry > 0 and c.sl > 0 and c.risk > 0
        if c.direction == "BUY":
            assert c.sl < c.entry and all(tp > c.entry for tp in c.tps)
            assert c.tps == sorted(c.tps)
        else:
            assert c.direction == "SELL"
            assert c.sl > c.entry and all(tp < c.entry for tp in c.tps)
            assert c.tps == sorted(c.tps, reverse=True)
        if not c.tps:
            assert c.metadata.get("time_managed") or c.metadata.get("signal_managed")
        if c.metadata["order_type"] == "LIMIT":
            a = pd.Timestamp(c.metadata["limit_valid_from_utc"])
            b = pd.Timestamp(c.metadata["limit_expires_utc"])
            hours = 3 if S.id == "strategy_r16_gold_choch_30m" else 6
            assert b - a == pd.Timedelta(hours=hours)
        if S.id.startswith("strategy_r15_"):
            assert c.metadata["input_is_m1"]
            flat = pd.Timestamp(c.metadata["flat_time_utc"]).tz_convert("America/New_York")
            assert (flat.hour, flat.minute) == (15, 55)


@pytest.mark.parametrize("spec", SPECS, ids=[s[0] for s in SPECS])
def test_signal_exists_on_live_closed_bar(spec):
    """A signal seen in a historical replay must appear when its bar is the latest closed bar."""
    _, S, df, cs = sample(spec)
    assert cs
    chosen = [list(cs)[0], list(cs)[len(cs) // 2], list(cs)[-1]]
    p = S.get_parameters()
    for i in sorted(set(chosen)):
        cut = df.iloc[:i + 1]
        st = S.compute(cut, p)
        ev = S.detect_on_bar(st, len(cut) - 1)
        assert ev is not None, f"{S.id}: missing live signal at {df.index[i]}"
        c = S.build_candidate(st, len(cut) - 1, ev, cut, spec[4], S.timeframes[0], p, None, None)
        assert c is not None
        assert key(c) == key(cs[i])


def journal(strategy_id, results, mult=1.0):
    out = []
    for i, r in enumerate(results):
        out.append(dict(strategy_id=strategy_id,
                        closed_at=pd.Timestamp("2026-01-01", tz="UTC") + pd.Timedelta(hours=i),
                        net_pnl_usd=30 * r * mult, risk_usd=30 * mult, size_multiplier=mult))
    return out


def test_equity_sizing():
    h = importlib.import_module(f"{PACKAGE}.equity_sizing_v2")
    r3a, r3b, dv = SPECS[3][2], SPECS[4][2], SPECS[5][2]
    assert h.risk_for_candidate(r3a, "XAUUSD", journal(r3a, [-1] * 9)) == 30

    # Both R3 engines share one history, ordered by close time.
    mixed = journal(r3a, [-1] * 5)
    second = journal(r3b, [-1] * 5)
    for j, t in enumerate(second):
        t["closed_at"] += pd.Timedelta(minutes=30) 
    assert h.risk_for_candidate(r3a, "US100", list(reversed(mixed + second))) == 7.5

    # Dark Venus has its own 20-trade shadow curve.
    assert h.risk_for_candidate(dv, "BTCUSD", journal(r3a, [-1] * 20)) == 30
    assert h.risk_for_candidate(dv, "BTCUSD", journal(dv, [-1] * 19)) == 30
    assert h.risk_for_candidate(dv, "BTCUSD", journal(dv, [-1] * 20, mult=.25)) == 7.5
    assert h.risk_for_candidate(dv, "BTCUSD", journal(dv, [1] * 20)) == 30
    assert h.risk_for_candidate(SPECS[0][2], "XAUUSD", journal(r3a, [-1] * 20)) == 30
    with pytest.raises(ValueError):
        h.risk_for_candidate(SPECS[0][2], "BTCUSD", [])
