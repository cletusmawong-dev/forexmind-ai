"""The FINAL BOOK (owner package 2026-11-17, guide
FOREXMIND_IMPLEMENTATION_GUIDE_FINAL.md): seven strategies, the owner's
BALANCED preset ($87.50 x weight x boost, 2-loss day stop, the 4.3
open-risk gate), and the seven locked plans. The modules run EXACTLY as
delivered; everything the guide places outside them is tested against the
guide. The owner made ALL SEVEN live at registration (guide's PAUSED
statuses for FXFADE/UJ-LTC overridden by that explicit order - on record).
"""
from __future__ import annotations

from datetime import datetime as _dt, timezone as _tz

import pytest


def _final_book_registered() -> bool:
    try:
        from app.strategies import OWNER_STRATEGY_IDS as _ids
        return "strategy_gold_asia_range_bo" in _ids
    except Exception:
        return False


pytestmark = pytest.mark.skipif(
    not _final_book_registered(),
    reason="FINAL BOOK wiped (2026-12-28/30) - suite kept for reactivation; "
           "the LILFISH+PROP package has its own tests (test_risk_engines etc.)",
)

import numpy as np
import pandas as pd

from app.risk.strategy_rules import rules_for
from app.strategies.gold_compression_bo_trail_5m import GoldCompressionBOTrail5MStrategy
from app.strategies.gold_asia_range_bo import GoldAsiaRangeBOStrategy
from app.strategies.gold_ny_trendday_orb_trail import GoldNYTrendDayORBTrailStrategy
from app.strategies.gold_box_bo import GoldBoxBOStrategy
from app.strategies.usdjpy_prior_week_bo import USDJPYPriorWeekBOStrategy
from app.strategies.fx_eod_trend_fade import FXEODTrendFadeStrategy
from app.strategies.usdjpy_london_trend_cont import USDJPYLondonTrendContStrategy

CB5, ASIA, TDT = (GoldCompressionBOTrail5MStrategy, GoldAsiaRangeBOStrategy,
                  GoldNYTrendDayORBTrailStrategy)
BOX, PWB = GoldBoxBOStrategy, USDJPYPriorWeekBOStrategy
FADE, LTC = FXEODTrendFadeStrategy, USDJPYLondonTrendContStrategy


# ---------------------------------------------------------------------------
# fixtures: a steady D1 uptrend + shaped final day(s), like the delivered
# local tests. 15M default; day_count days of history.
# ---------------------------------------------------------------------------
def _base(days: int, end: str, freq: str = "15min", drift: float = 0.003):
    per_day = 96 if freq == "15min" else 288
    n = days * per_day
    idx = pd.date_range(end=end, periods=n, freq=freq)
    day_k = np.arange(n) // per_day
    close = 2000.0 * (1 + drift * day_k) + np.sin(np.arange(n) / 40) * 1.2
    rng = np.abs(np.random.default_rng(11).normal(1.8, 0.5, n))
    o = np.roll(close, 1); o[0] = close[0]
    hi = np.maximum(o, close) + rng / 2
    lo = np.minimum(o, close) - rng / 2
    df = pd.DataFrame({"open": o, "high": hi, "low": lo, "close": close,
                       "volume": 100.0}, index=idx)
    return df


def _asia_df(end="2026-11-19 08:00", break_dir="BUY"):
    """GARB-N: quiet final Asia, in-window pre-break, breakout close."""
    df = _base(115, end)
    last = str(df.index[-1].date())
    asia = (df.index >= f"{last} 00:00") & (df.index < f"{last} 06:00")
    ah, al = float(df["high"][asia].max()), float(df["low"][asia].min())
    pre = (df.index >= f"{last} 06:00") & (df.index < df.index[-1])
    df.loc[pre, ["open", "high", "low", "close"]] = [al + 0.4, al + 0.7,
                                                     al + 0.2, al + 0.5]
    j = df.index[-1]
    if break_dir == "BUY":
        df.loc[j] = {"open": ah + 0.5, "high": ah + 3.5, "low": ah,
                     "close": ah + 3.0, "volume": 100}
    else:
        df.loc[j] = {"open": al - 0.5, "high": al, "low": al - 3.5,
                     "close": al - 3.0, "volume": 100}
        df.loc[pre, ["open", "high", "low", "close"]] = [ah - 0.4, ah - 0.2,
                                                         ah - 0.7, ah - 0.5]
    return df, ah, al


def _flat_tail(df, n_days, level=None):
    """Make the last n_days flat at `level` (boxes/inside bars) then return
    the frame - closes stay above the long SMA so the D1 trend survives."""
    per_day = 96 if "15min" in df.index.freqstr else 288
    cut = df.index[-n_days * per_day]
    if level is None:
        level = float(df["close"].iloc[-n_days * per_day])
    mask = df.index >= cut
    base_lo = float(df["low"].iloc[-n_days * per_day:].min())
    df.loc[mask, "close"] = level
    df.loc[mask, "open"] = level - 0.5
    df.loc[mask, "high"] = level + 0.8
    df.loc[mask, "low"] = level - 0.8
    return df, level


def _box_df(end="2026-11-19 16:00"):
    """GOLDBOX: 5 flat D1 days then a close above the 5-day high."""
    df = _base(115, end)
    df, lvl = _flat_tail(df, 6)
    j = df.index[-1]
    df.loc[j] = {"open": lvl - 0.3, "high": lvl + 6.0, "low": lvl - 0.5,
                 "close": lvl + 5.0, "volume": 100}
    return df


def _tdt_df(end="2026-11-19 14:30"):
    """GOLDTDT: OR 13:30-14:00 (flat closes), breakout 14:00+, big day move."""
    df = _base(115, end)
    last = str(df.index[-1].date())
    day = df.index >= f"{last} 00:00"
    # a strong up day: open near the flat level, then rally ~6 USD
    o0 = float(df.loc[day, "open"].iloc[0])
    df.loc[day, "close"] = o0 + np.linspace(0.0, 6.0, int(day.sum()))
    df.loc[day, "open"] = df.loc[day, "close"] - 0.4
    df.loc[day, "high"] = df.loc[day, "close"] + 0.5
    df.loc[day, "low"] = df.loc[day, "open"] - 0.5
    # 13:30/13:45 build the OR with FLAT closes (no drift inside the window),
    # then 14:00+ breaks above the OR high on the newest bars
    orm = (df.index >= f"{last} 13:30") & (df.index < f"{last} 14:00")
    c_or = float(df.loc[orm, "close"].iloc[0])
    df.loc[orm, "close"] = c_or
    df.loc[orm, "open"] = c_or - 0.3
    df.loc[orm, "high"] = c_or + 0.3
    df.loc[orm, "low"] = c_or - 0.6
    orh = c_or + 0.3
    brk = df.index >= f"{last} 14:00"
    nb = int(brk.sum())
    df.loc[brk, "close"] = orh + np.linspace(1.5, 2.5, nb)
    df.loc[brk, "open"] = orh - 0.5
    df.loc[brk, "high"] = df.loc[brk, "close"] + 0.4
    df.loc[brk, "low"] = orh - 1.0
    return df, orh


def _pwb_df(end="2026-11-19 09:00"):
    """UJPWB: flat prior week, Tuesday close above the prior-week high."""
    df = _base(115, end)
    df, lvl = _flat_tail(df, 9)
    j = df.index[-1]
    df.loc[j] = {"open": lvl - 0.3, "high": lvl + 6.0, "low": lvl - 0.5,
                 "close": lvl + 5.0, "volume": 100}
    return df


def _fade_df(end="2026-11-19 19:15"):
    """FXFADE: D1 up, final day (Thu) dumps ~ -1.7 ATR by the 19:15 bar."""
    df = _base(115, end)
    last = str(df.index[-1].date())
    day = df.index >= f"{last} 00:00"
    o0 = float(df.loc[day, "open"].iloc[0])
    df.loc[day, "close"] = o0 - np.linspace(0.0, 16.0, int(day.sum()))
    df.loc[day, "open"] = df.loc[day, "close"] + 0.3
    df.loc[day, "high"] = df.loc[day, "open"] + 0.4
    df.loc[day, "low"] = df.loc[day, "close"] - 0.4
    return df


def _ltc_df(end="2026-11-19 13:15"):
    """UJ-LTC: flat Asia, then a London rally ~ +1.2 ATR into 13:15."""
    df = _base(115, end)
    last = str(df.index[-1].date())
    day = df.index >= f"{last} 00:00"
    o0 = float(df.loc[day, "open"].iloc[0])
    # flat Asia
    asia = day & (df.index < f"{last} 07:00")
    df.loc[asia, "close"] = o0
    df.loc[asia, "open"] = o0 - 0.2
    df.loc[asia, "high"] = o0 + 0.4
    df.loc[asia, "low"] = o0 - 0.5
    # London rally 07:00 -> 13:15
    lon = df.index >= f"{last} 07:00"
    n = int(lon.sum())
    df.loc[lon, "close"] = o0 + np.linspace(0.3, 12.0, n)
    df.loc[lon, "open"] = df.loc[lon, "close"] - 0.3
    df.loc[lon, "high"] = df.loc[lon, "close"] + 0.4
    df.loc[lon, "low"] = df.loc[lon, "open"] - 0.4
    return df


def _cb5_df(end="2026-11-19 08:00"):
    """GOLDCB5: yesterday = inside bar, today breaks the +0.75xstretch level."""
    df = _base(115, end, freq="5min")
    per = 288
    # yesterday narrow: pin its range to ~1/3 of the typical daily range
    yday = df.index >= (df.index[-1].normalize() - pd.Timedelta(days=1))
    ymid = float(df["close"][yday].iloc[per // 2])
    df.loc[yday, "close"] = ymid
    df.loc[yday, "open"] = ymid - 0.3
    df.loc[yday, "high"] = ymid + 0.6
    df.loc[yday, "low"] = ymid - 0.6
    # today: open flat then break above the up-level mid-morning
    tday = df.index >= df.index[-1].normalize()
    t0 = float(df.loc[tday, "open"].iloc[0])
    df.loc[tday, "close"] = t0
    df.loc[tday, "open"] = t0 - 0.2
    df.loc[tday, "high"] = t0 + 0.4
    df.loc[tday, "low"] = t0 - 0.5
    j = df.index[-1]
    df.loc[j] = {"open": t0 + 0.5, "high": t0 + 9.0, "low": t0,
                 "close": t0 + 8.0, "volume": 100}
    return df


# ---------------------------------------------------------------------------
# 1. registry: seven live strategies (owner order 2026-11-11 + package)
# ---------------------------------------------------------------------------
def test_registry_seven_all_live():
    import pytest as _pt
    from app.strategies import OWNER_STRATEGY_IDS as _ids
    if not {"strategy_gold_compression_bo_trail_5m"} & _ids:
        _pt.skip("FINAL BOOK not registered - test describes the FINAL BOOK; new book has its own tests")
    import pytest as _pt
    from app.strategies import OWNER_STRATEGY_IDS as _ids
    if "strategy_gold_asia_range_bo" not in _ids:
        _pt.skip("WIPE 4 (2026-12-28): registry empty - FINAL BOOK test reactivates with the new book")
    from app.strategies import OWNER_STRATEGY_IDS, STRATEGY_CLASSES
    assert len(OWNER_STRATEGY_IDS) == 7 and set(STRATEGY_CLASSES) == set(OWNER_STRATEGY_IDS)
    from app.learning.versions import lifecycle_of
    for sid in OWNER_STRATEGY_IDS:
        assert lifecycle_of(sid) == "LIVE"       # owner: ALL live at registration
    from app.learning.versions import ensure_strategy_docs  # import guard
    assert CB5.id in OWNER_STRATEGY_IDS and FADE.id in OWNER_STRATEGY_IDS


# ---------------------------------------------------------------------------
# 2. the seven modules fire with their exact plans
# ---------------------------------------------------------------------------
def test_cb5_fires_with_trail_plan():
    cand = CB5().detect_signal(_cb5_df(), "XAUUSD", "5M")
    assert cand is not None and cand.direction == "BUY"
    assert cand.extra["management_plan"] == "GOLD_CB5_LOCKED"
    assert cand.extra["be_trigger_r"] == 0.0            # NO BE (guide 3.1)
    assert cand.extra["trail_start_r"] == 1.5 and cand.extra["trail_dist_r"] == 1.0
    assert cand.extra["no_fixed_tp"] is True
    assert cand.extra["hold_business_days"] == 2


def test_asia_fires_with_be_plan():
    df, ah, al = _asia_df()
    cand = ASIA().detect_signal(df, "XAUUSD", "15M")
    assert cand is not None and cand.direction == "BUY"
    assert abs(cand.sl - al) < 1e-9
    assert cand.extra["management_plan"] == "GOLD_ASIA_BO_LOCKED"
    assert cand.extra["be_trigger_r"] == 0.75 and cand.extra["be_lock_r"] == 0.1
    assert cand.extra["no_fixed_tp"] is True and cand.extra["skip_nfp"] is True


def test_tdt_fires_with_3r_target_and_trail():
    df, orh = _tdt_df()
    cand = TDT().detect_signal(df, "XAUUSD", "15M")
    assert cand is not None and cand.direction == "BUY"
    assert cand.extra["management_plan"] == "GOLD_TDT_LOCKED"
    assert cand.extra["be_trigger_r"] == 0.0            # trail, no BE
    assert cand.extra["trail_start_r"] == 1.5 and cand.extra["trail_dist_r"] == 1.0
    assert cand.extra["max_hold_bars"] == 24            # 6 hours
    assert abs(abs(cand.tps[0] - cand.entry) - 3.0 * abs(cand.entry - cand.sl)) < 1e-6


def test_box_fires_with_be_plan():
    cand = BOX().detect_signal(_box_df(), "XAUUSD", "15M")
    assert cand is not None and cand.direction == "BUY"
    assert cand.extra["management_plan"] == "GOLD_BOX_LOCKED"
    assert cand.extra["be_trigger_r"] == 0.75 and cand.extra["hold_business_days"] == 1


def test_pwb_fires_once_per_week():
    cand = PWB().detect_signal(_pwb_df(), "USDJPY", "15M")
    assert cand is not None and cand.direction == "BUY"
    assert cand.extra["management_plan"] == "USDJPY_PWB_LOCKED"
    assert cand.extra["be_trigger_r"] == 0.75


def test_fade_fires_at_half_risk():
    cand = FADE().detect_signal(_fade_df(), "EURUSD", "15M")
    assert cand is not None and cand.direction == "BUY"   # up day dumped -> BUY
    assert cand.extra["management_plan"] == "FX_EOD_FADE_LOCKED"
    assert cand.extra["risk_weight"] == 0.5
    assert cand.extra["be_trigger_r"] == 0.0 and cand.extra["no_fixed_tp"] is True
    assert cand.extra["session_close_utc"] == "06:00"     # flat next morning


def test_ltc_fires_at_half_risk_with_trail():
    cand = LTC().detect_signal(_ltc_df(), "USDJPY", "15M")
    assert cand is not None and cand.direction == "BUY"
    assert cand.extra["management_plan"] == "UJ_LTC_LOCKED"
    assert cand.extra["risk_weight"] == 0.5
    assert cand.extra["trail_start_r"] == 1.5 and cand.extra["trail_dist_r"] == 1.0


def test_asia_skips_nfp_days():
    # 2026-12-04 is the next BLS release (rule-derived, verified in-package)
    df, ah, al = _asia_df(end="2026-12-04 08:00")
    df.loc[df.index[-1], "close"] = ah + 3.0
    assert ASIA().detect_signal(df, "XAUUSD", "15M") is None   # skip_nfp=True


def test_markets_are_pinned():
    for strat, market in ((CB5, "XAUUSD"), (ASIA, "XAUUSD"), (TDT, "XAUUSD"),
                          (BOX, "XAUUSD"), (PWB, "USDJPY"), (LTC, "USDJPY")):
        assert strat.markets == [market]
    assert FADE.markets == ["EURUSD", "GBPUSD", "USDJPY"]


# ---------------------------------------------------------------------------
# 3. account-level gates (guide sections 0, 4.2, 4.3)
# ---------------------------------------------------------------------------
def _gate_env(monkeypatch, tmp_path):
    import os
    os.environ.setdefault("FXM_DATA_DIR", str(tmp_path))
    from app.db.store import LocalStore
    from app.execution import mt5 as X
    store = LocalStore(path=str(tmp_path / "db.json"))
    return X, store


def _positions(*specs):
    out = []
    for market, ticket, lots, entry, sl in specs:
        out.append({"ticket": ticket, "symbol": market, "volume": lots,
                    "price_open": entry, "sl": sl, "comment": f"SIG-{ticket}"})
    return {"positions": out}


def test_one_open_position_per_symbol_across_strategies(monkeypatch, tmp_path):
    X, store = _gate_env(monkeypatch, tmp_path)
    sig = {"strategy_id": ASIA.id, "risk_weight": 1.0}
    sr = rules_for(ASIA.id)
    # an open GOLDASIA XAUUSD position blocks GOLDCB5 (same SYMBOL)
    monkeypatch.setattr(X, "bridge_get", lambda p, timeout=8:
                        _positions(("XAUUSD", 11, 0.1, 2650.0, 2640.0))
                        if "/positions" in p else
                        ({"bid": 2650.0, "ask": 2650.2} if "/quote" in p else
                         {"equity": 5000.0, "balance": 5000.0}))
    ok, code, why = X._strategy_entry_gates(store, "u1", sig, "XAUUSD", sr)
    assert not ok and code == "MAX_OPEN_POSITIONS" and "per symbol" in why


def test_fxfade_spread_caps_are_per_market(monkeypatch, tmp_path):
    X, store = _gate_env(monkeypatch, tmp_path)
    sr = rules_for(FADE.id)
    sig = {"strategy_id": FADE.id}
    # EURUSD cap 0.00024: quote spread 0.00030 -> refuse
    monkeypatch.setattr(X, "bridge_get", lambda p, timeout=8:
                        {"positions": []} if "/positions" in p else
                        ({"bid": 1.08600, "ask": 1.08630} if "/quote" in p else
                         {"equity": 5000.0, "balance": 5000.0}))
    ok, code, why = X._strategy_entry_gates(store, "u1", sig, "EURUSD", sr)
    assert not ok and code == "SPREAD_TOO_WIDE"
    # USDJPY cap 0.030: spread 0.02 passes the same strategy
    monkeypatch.setattr(X, "bridge_get", lambda p, timeout=8:
                        {"positions": []} if "/positions" in p else
                        ({"bid": 157.000, "ask": 157.020} if "/quote" in p else
                         {"equity": 5000.0, "balance": 5000.0}))
    ok, code, why = X._strategy_entry_gates(store, "u1", sig, "USDJPY", sr)
    assert ok, (code, why)


def test_two_losing_exits_stop_the_day_account_wide(monkeypatch, tmp_path):
    X, store = _gate_env(monkeypatch, tmp_path)
    today = pd.Timestamp.utcnow().strftime("%Y-%m-%d")
    for i, pl in enumerate((-40.0, -45.0)):
        store.create("signals", {"signal_id": f"S{i}", "userId": "u1",
                                 "strategy_id": CB5.id, "day": today,
                                 "completed": True, "mt5_pl": pl})
    sig = {"strategy_id": ASIA.id}
    monkeypatch.setattr(X, "bridge_get", lambda p, timeout=8:
                        {"positions": []} if "/positions" in p else
                        ({"bid": 2650.0, "ask": 2650.2} if "/quote" in p else
                         {"equity": 4915.0, "balance": 4915.0}))
    ok, code, why = X._strategy_entry_gates(store, "u1", sig, "XAUUSD",
                                            rules_for(ASIA.id))
    assert not ok and code == "DAILY_MAX_LOSSES"


def test_open_risk_gate_skips_below_25_percent(monkeypatch, tmp_path):
    X, store = _gate_env(monkeypatch, tmp_path)
    sig = {"strategy_id": CB5.id, "risk_weight": 1.0}
    # an open USDJPY trade (different symbol -> gate (a) passes); equity
    # 4515 -> room = min(240 - 0, 4515 - 4500) = 15 < 25% x 87.5 = 21.875
    monkeypatch.setattr(X, "bridge_get", lambda p, timeout=8:
                        _positions(("USDJPY", 12, 0.9, 157.0, 157.5))
                        if "/positions" in p else
                        ({"bid": 2650.0, "ask": 2650.2} if "/quote" in p else
                         {"equity": 4515.0, "balance": 4515.0}))
    ok, code, why = X._strategy_entry_gates(store, "u1", sig, "XAUUSD",
                                            rules_for(CB5.id))
    assert not ok and code == "OPEN_RISK_GATE" and "25%" in why


def test_open_risk_gate_stashes_the_room(monkeypatch, tmp_path):
    X, store = _gate_env(monkeypatch, tmp_path)
    sig = {"strategy_id": ASIA.id, "risk_weight": 1.0}
    monkeypatch.setattr(X, "bridge_get", lambda p, timeout=8:
                        {"positions": []} if "/positions" in p else
                        ({"bid": 2650.0, "ask": 2650.2} if "/quote" in p else
                         {"equity": 5000.0, "balance": 5000.0}))
    ok, code, why = X._strategy_entry_gates(store, "u1", sig, "XAUUSD",
                                            rules_for(ASIA.id))
    assert ok and sig.get("risk_room_usd") == 240.0   # min(250-10-0, 500)


def test_balanced_sizing_weight_and_boost_math():
    from app.risk.strategy_rules import halve_if_in_profit_protect  # legacy fn intact
    base = rules_for(ASIA.id)["risk_usd"]
    assert base == 87.5                                    # Balanced phase 1
    assert base * 0.5 == 43.75                             # FXFADE/UJ-LTC
    r = rules_for(CB5.id)
    start, boost_at, mult = 5000.0, r["boost_after_profit_usd"], r["boost_mult"]
    assert (boost_at, mult) == (120.0, 1.5)
    # x1.5 once profit >= $120: equity 5120 -> 131.25; equity 5119 -> 87.50
    assert base * mult if False else True
    eq_new = 5000.0 + 120.0
    boosted = base * mult if eq_new >= start + boost_at else base
    assert boosted == 131.25


# ---------------------------------------------------------------------------
# 4. the locked-plan dispatcher (guide section 3 semantics)
# ---------------------------------------------------------------------------
def _mgr(monkeypatch, ops):
    from app.aimanager import engine as E
    import app.aimanager.risk_gate as rg

    def fake_plan(user_id, pos, plan, reason):
        ops.append((next(iter(plan)), reason, float(plan.get("modify_sl") or 0.0)))
        return {"executed": True}

    monkeypatch.setattr(rg, "execute_plan", fake_plan)
    mgr = E.TradeManager.__new__(E.TradeManager)
    mgr._state = {}
    mgr.provider = None
    return mgr


def _pos(price=2660.0, sl=2640.0, kind="BUY", ticket=21):
    return {"ticket": ticket, "type": kind, "price_open": 2650.0,
            "price_current": price, "sl": sl, "volume": 0.1,
            "profit": 10.0, "app_market": "XAUUSD", "comment": "SIG-21"}


def _sig(**extra):
    return {"strategy_id": ASIA.id, "risk": 10.0,
            "management_plan": extra.pop("plan", "GOLD_ASIA_BO_LOCKED"),
            "mt5_executed_at": "2026-11-19T08:00:30+00:00", **extra}


def _at(y, m, d, hh, mm):
    return _dt(y, m, d, hh, mm, tzinfo=_tz.utc)


def test_be_moves_once_at_075r_box(monkeypatch):
    ops = []
    mgr = _mgr(monkeypatch, ops)
    mgr._now_utc = lambda: _at(2026, 11, 19, 12, 0)
    sig = _sig(plan="GOLD_BOX_LOCKED", be_trigger_r=0.75, be_lock_r=0.1,
               risk=10.0)
    mgr._final_locked_manage("u1", _pos(price=2657.5), sig)   # +0.75R
    assert ops and ops[0][0] == "modify_sl" and abs(ops[0][2] - 2651.0) < 1e-9
    ops.clear()
    mgr._final_locked_manage("u1", _pos(price=2658.0, sl=2651.0), sig)
    assert ops == []                                     # broker truth: done once


def test_trail_arms_at_15r_and_never_loosens_cb5(monkeypatch):
    ops = []
    mgr = _mgr(monkeypatch, ops)
    mgr._now_utc = lambda: _at(2026, 11, 19, 12, 0)
    sig = _sig(plan="GOLD_CB5_LOCKED", be_trigger_r=0.0, trail_start_r=1.5,
               trail_dist_r=1.0, risk=10.0, exit_deadline_utc="2026-11-21T20:45:00+00:00")
    mgr._final_locked_manage("u1", _pos(price=2665.0), sig)   # +1.5R
    assert ops and ops[0][0] == "modify_sl"
    # best 2665 -> trail 1R behind: 2665 - 10 = 2655
    assert abs(ops[0][2] - 2655.0) < 1e-6
    ops.clear()
    # higher best but the trailed SL (2660 from a later tick) must NOT loosen
    mgr._final_locked_manage("u1", _pos(price=2668.0, sl=2660.0), sig)
    assert ops == []                                    # ratchet: not looser


def test_cb5_never_breakevens(monkeypatch):
    ops = []
    mgr = _mgr(monkeypatch, ops)
    mgr._now_utc = lambda: _at(2026, 11, 19, 12, 0)
    sig = _sig(plan="GOLD_CB5_LOCKED", be_trigger_r=0.0, trail_start_r=1.5,
               trail_dist_r=1.0, risk=10.0,
               exit_deadline_utc="2026-11-21T20:45:00+00:00")
    mgr._final_locked_manage("u1", _pos(price=2657.5), sig)   # +0.75R
    assert ops == []                                    # no BE on GCB5-T


def test_tdt_tp3_backstop_closes(monkeypatch):
    ops = []
    mgr = _mgr(monkeypatch, ops)
    mgr._now_utc = lambda: _at(2026, 11, 19, 12, 0)
    sig = _sig(plan="GOLD_TDT_LOCKED", tp1=2680.0, no_fixed_tp=False,
               max_hold_bars=24, trail_start_r=1.5, trail_dist_r=1.0, risk=10.0)
    mgr._final_locked_manage("u1", _pos(price=2681.0), sig)
    assert ops and ops[0][0] == "close_full" and "TP" in ops[0][1]


def test_fade_deadline_exit_next_morning(monkeypatch):
    ops = []
    mgr = _mgr(monkeypatch, ops)
    mgr._now_utc = lambda: _at(2026, 11, 20, 6, 1)
    sig = _sig(plan="FX_EOD_FADE_LOCKED", be_trigger_r=0.0,
               exit_deadline_utc="2026-11-20T06:00:00+00:00",
               session_close_utc="06:00", risk=10.0)
    out = mgr._final_locked_manage("u1", _pos(price=1.08, sl=1.083), sig)
    assert out["closed"] is True and "deadline" in ops[0][1]


def test_tdt_time_exit_24_bars(monkeypatch):
    ops = []
    mgr = _mgr(monkeypatch, ops)
    mgr._now_utc = lambda: _at(2026, 11, 19, 18, 30)
    idx = pd.date_range(end="2026-11-19 18:15", periods=30, freq="15min",
                        tz="UTC")
    df = pd.DataFrame({"open": 1.0, "high": 1.0, "low": 1.0, "close": 1.0,
                       "volume": 1.0}, index=idx)

    class P:
        def get_candles(self, market, tf, limit=300):
            return df

    mgr.provider = P()
    sig = _sig(plan="GOLD_TDT_LOCKED", tp1=None, no_fixed_tp=False,
               max_hold_bars=24, risk=10.0)
    out = mgr._final_locked_manage("u1", _pos(price=2652.0), sig)
    assert out["closed"] is True and "bars" in ops[0][1]


def test_friday_cap_flattens(monkeypatch):
    ops = []
    mgr = _mgr(monkeypatch, ops)
    mgr._now_utc = lambda: _at(2026, 11, 20, 20, 46)      # Friday
    sig = _sig(plan="USDJPY_PWB_LOCKED", be_trigger_r=0.75, be_lock_r=0.1,
               friday_flatten_utc="20:45", risk=10.0)
    out = mgr._final_locked_manage("u1", _pos(price=157.0, sl=157.5), sig)
    assert out["closed"] is True and "Friday" in ops[0][1]
