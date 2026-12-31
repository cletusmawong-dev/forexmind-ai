"""Live LILFISH trailing floor, persistence, cushion sizing and floor guards."""
from __future__ import annotations

import copy
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from execution.startup_self_check import run_startup_self_check
from risk.lot_sizing import DEFAULT_SYMBOL_SPECS
from risk.profile_loader import _parse_subset, load_account_profiles
from risk.risk_engine_lilfish import (
    LilfishAccountState,
    LilfishRiskConfig,
    LilfishRiskEngine,
    OpenOrderRisk,
)
from risk.risk_engine_prop import PropPassRiskEngine, PropRiskConfig

ROOT = Path(__file__).resolve().parents[1]
XAU = DEFAULT_SYMBOL_SPECS["XAUUSD"]


def utc(*args):
    return datetime(*args, tzinfo=timezone.utc)


@pytest.fixture
def profiles(tmp_path):
    cfg = load_account_profiles(ROOT / "config" / "account_profiles.yaml")
    for name, acct in cfg["accounts"].items():
        for key in ("phase_state_file", "risk_state_file", "trade_manager_state_file"):
            if key in acct:
                acct[key] = str(tmp_path / f"{name}_{key}.json")
    return cfg


def make(profiles, seed=None):
    acct = profiles["accounts"]["LILFISH"]
    acct["risk_config"]["current_floor_usd"] = seed
    return LilfishRiskEngine.from_account_profile("LILFISH", acct)


def entry(e, balance, equity=None, orders=(), realized=None):
    eq = balance if equity is None else equity
    st = e.build_account_state(balance, eq, tuple(orders))
    if realized is not None:
        st = LilfishAccountState(balance, eq, st.daily_ref_equity, realized, tuple(orders))
    return e.evaluate_entry(st, "XAUUSD", "s2b", 2650.0, 2645.0, "BUY", XAU)


def check(profiles, tmp_path):
    ids = {s for a in profiles["accounts"].values() for k in
           ("strategy_ids", "challenge_strategy_ids", "funded_strategy_ids") for s in a.get(k, [])}
    return run_startup_self_check(profiles, ids, DEFAULT_SYMBOL_SPECS, tmp_path / "state")


def test_default_floor_and_utc_trailing(profiles):
    e = make(profiles)
    initial = LilfishAccountState(5027.0, 5027.0, 5027.0)
    assert not e.evaluate_entry(initial, "XAUUSD", "s2b", 2650, 2645, "BUY", XAU).allow

    assert e.on_tick_or_bar(utc(2027, 1, 4, 10), 5027.0, 5027.0)
    assert e.current_floor == 4527.0
    # Intraday highs do not move the floor before the reset.
    assert not e.on_tick_or_bar(utc(2027, 1, 4, 23, 59, 59), 5120.0, 5180.0)
    assert e.current_floor == 4527.0
    assert e.on_tick_or_bar(utc(2027, 1, 5, 0), 5120.0, 5180.0)
    assert e.current_floor == 4680.0
    # Losses never lower the floor.
    e.on_tick_or_bar(utc(2027, 1, 6, 0), 5000.0, 4990.0)
    assert e.current_floor == 4680.0

    low = LilfishRiskEngine()
    low.on_tick_or_bar(utc(2027, 1, 4), 4980.0, 4970.0)
    assert low.current_floor == 4500.0

    known = LilfishRiskEngine()
    known.on_tick_or_bar(utc(2027, 1, 4, 12), 5020.0, 5020.0, start_of_day_reference=5100.0)
    assert known.current_floor == 4600.0


def test_dashboard_seed_persistence_and_restart(profiles):
    e = make(profiles, seed=4550.0)
    e.on_tick_or_bar(utc(2027, 1, 4, 10), 5027.0, 5027.0)
    assert e.current_floor == 4550.0
    e.record_closed_trade(-30.0)

    restarted = make(profiles, seed=4550.0)
    assert restarted.current_floor == 4550.0
    assert not restarted.on_tick_or_bar(utc(2027, 1, 4, 15), 4970.0, 4970.0)
    assert restarted.saved.day_realized_pnl_usd == -30.0

    restarted.on_tick_or_bar(utc(2027, 1, 5), 5200.0, 5190.0)
    assert restarted.current_floor == 4700.0
    assert restarted.saved.day_realized_pnl_usd == 0.0

    # Neither an old seed, a lower changed seed, nor removing it lowers the saved floor.
    assert make(profiles, seed=4550.0).current_floor == 4700.0
    assert make(profiles, seed=4600.0).current_floor == 4700.0
    assert make(profiles, seed=None).current_floor == 4700.0
    # A higher dashboard value raises it immediately.
    assert make(profiles, seed=4720.0).current_floor == 4720.0
    saved = json.loads(Path(profiles["accounts"]["LILFISH"]["risk_state_file"]).read_text())
    assert saved["trailing_floor_usd"] == 4720.0


@pytest.mark.parametrize("cushion,expected", [
    (100.0, (15.0, 3)),
    (299.99, (15.0, 3)),
    (300.0, (30.0, 3)),
    (499.99, (30.0, 3)),
    (500.0, (40.0, 2)),
    (540.0, (40.0, 2)),
])
def test_cushion_ladder_shared_with_funded_aqua(cushion, expected, tmp_path):
    e = LilfishRiskEngine()
    e.on_tick_or_bar(utc(2027, 1, 4), 5027.0, 5027.0)
    e.on_tick_or_bar(utc(2027, 1, 5), 5200.0, 5200.0)
    assert e.current_tier(4700.0 + cushion) == expected

    path = tmp_path / "prop.json"
    p = PropPassRiskEngine(PropRiskConfig(firm="aqua_2step_pro"), state_path=path)
    p.advance_stage()
    p.advance_stage()
    p.on_tick_or_bar(utc(2027, 1, 4), 5200.0, 5200.0)
    resumed = PropPassRiskEngine(PropRiskConfig(firm="aqua_2step_pro"), state_path=path)
    assert resumed.current_floors()[0] == 4700.0
    assert resumed.funded_lilfish.current_tier(4700.0 + cushion) == expected

    # A newly issued phase gets a fresh floor, even though the previous one was higher.
    q = PropPassRiskEngine(PropRiskConfig(firm="aqua_2step_pro"))
    q.on_tick_or_bar(utc(2027, 1, 4), 5300.0, 5300.0)
    q.advance_stage()
    assert q.funded_lilfish.current_floor == 4500.0


def test_floor_proximity_blocks_projected_loss(profiles):
    e = make(profiles, seed=4700.0)
    e.on_tick_or_bar(utc(2027, 1, 4, 8), 4760.0, 4760.0)
    one = OpenOrderRisk("US100", "k17", 15.0)
    two = OpenOrderRisk("USDJPY", "s2b", 15.0)
    assert entry(e, 4760.0, orders=(one,)).allow          # 4760 - 30 = 4730
    # 4760 - 45 = 4715: still above 4710.
    assert entry(e, 4760.0, orders=(one, two)).allow

    e.record_closed_trade(-10.0)
    d = entry(e, 4750.0, orders=(one, two))             # 4750 - 45 = 4705
    assert not d.allow and d.reason == "trailing_floor_risk"

    # Equality with floor + $10 is blocked; a dollar more is allowed.
    f = LilfishRiskEngine(LilfishRiskConfig(current_floor_usd=4500.0))
    f.on_tick_or_bar(utc(2027, 1, 4), 4525.0, 4525.0)
    assert not entry(f, 4525.0).allow
    assert entry(f, 4526.0).allow


@pytest.mark.parametrize("equity,action", [
    (4711.0, "OK"),
    (4710.0, "EMERGENCY_FLATTEN"),
    (4690.0, "EMERGENCY_FLATTEN"),
])
def test_floor_flatten_has_priority(profiles, equity, action):
    e = make(profiles, seed=4700.0)
    e.on_tick_or_bar(utc(2027, 1, 4), equity, equity)
    g = e.check_floating_guard(e.build_account_state(equity, equity))
    assert g.action == action

    if action == "EMERGENCY_FLATTEN":
        # Floating loss of $91 alone would only block; the floor guard must still flatten.
        st = e.build_account_state(equity + 91.0, equity,
                                   (OpenOrderRisk("US100", "k17", 30.0, -91.0),))
        assert e.check_floating_guard(st).action == "EMERGENCY_FLATTEN"
        p = PropPassRiskEngine(PropRiskConfig(firm="aqua_2step_pro"))
        p.advance_stage()
        p.advance_stage()
        p.phase.trailing_floor_usd = 4700.0
        assert p.check_floating_guard(equity, equity, ()).action == "EMERGENCY_FLATTEN"


def test_retained_daily_and_floating_limits(profiles):
    e = make(profiles, 4527.0)
    e.on_tick_or_bar(utc(2027, 1, 4), 5027.0, 5027.0)
    assert e.cfg.daily_stop_usd == -150.0

    floating90 = (OpenOrderRisk("US100", "k17", 90.0, -90.0),)
    floating95 = (OpenOrderRisk("US100", "k17", 90.0, -95.0),)
    assert e.check_floating_guard(e.build_account_state(5027, 4937, floating90)).action == "BLOCK_NEW"
    assert e.check_floating_guard(e.build_account_state(5027, 4932, floating95)).action == "EMERGENCY_FLATTEN"

    e.record_closed_trade(-150.0)
    e2 = make(profiles, 4527.0)
    st = LilfishAccountState(4877.0, 4877.0, 4877.0)  # caller omitted the persisted daily loss
    d = e2.evaluate_entry(st, "XAUUSD", "s2b", 2650, 2645, "BUY", XAU)
    assert not d.allow and d.reason == "daily_stop_reached"
    e2.on_tick_or_bar(utc(2027, 1, 5), 4877.0, 4877.0)
    assert entry(e2, 4877.0).allow


def test_funded_blue_guardian_keeps_static_rules():
    p = PropPassRiskEngine(PropRiskConfig(firm="blue_guardian"))
    p.advance_stage()
    p.advance_stage()
    p.on_tick_or_bar(utc(2027, 1, 4, 23), 5300.0, 5300.0)
    f = p.funded_lilfish
    assert not f.trailing and f.current_floor == 4600.0
    assert f.current_tier(4999.0) == (15.0, 3)
    assert f.current_tier(5100.0) == (30.0, 3)
    assert f.current_tier(5300.0) == (40.0, 2)
    assert f.check_floating_guard(LilfishAccountState(4620.0, 4620.0, 4620.0)).action == "EMERGENCY_FLATTEN"


def test_startup_validates_live_trailing_profile(profiles, tmp_path):
    rep = check(profiles, tmp_path)
    assert rep.ok, rep.errors
    # shipped config (owner 2026-12-31): dashboard floor seed 4500.0 set ->
    # no null-seed warning; the warning path is exercised below with null
    assert not any(w.name == "floor_seed:LILFISH" for w in rep.warnings)
    # Startup validation must not create or initialize the risk state.
    path = Path(profiles["accounts"]["LILFISH"]["risk_state_file"])
    assert not path.exists()

    null_seed = copy.deepcopy(profiles)
    null_seed["accounts"]["LILFISH"]["risk_config"]["current_floor_usd"] = None
    rep = check(null_seed, tmp_path)
    assert rep.ok and any(w.name == "floor_seed:LILFISH" for w in rep.warnings)

    profiles["accounts"]["LILFISH"]["risk_config"]["current_floor_usd"] = 4527.0
    rep = check(profiles, tmp_path)
    assert rep.ok and not any(w.name == "floor_seed:LILFISH" for w in rep.warnings)

    mutations = [
        lambda a: a["risk_config"].update(drawdown_type="static"),
        lambda a: a["risk_config"].update(current_floor_usd=4400.0),
        lambda a: a["risk_config"].update(current_floor_usd="oops"),
        lambda a: a["risk_config"].update(daily_reset_tz="America/New_York"),
        lambda a: a["risk_config"].update(tier_high_threshold_usd=5250.0, floor_flatten_buffer_usd=0),
        lambda a: a.pop("risk_state_file"),
        lambda a: a.update(firm="blue_guardian"),
        lambda a: a.update(risk_state_file=a["trade_manager_state_file"]),
        # PROP_PASS is disabled in the shipped config (owner 2026-12-31) -
        # collide against the ENABLED aqua-challenge variant's state file
        lambda a: a.update(risk_state_file=profiles["accounts"]["PROP_PASS_AQUA"]["phase_state_file"]),
    ]
    for mutate in mutations:
        c = copy.deepcopy(profiles)
        mutate(c["accounts"]["LILFISH"])
        assert not check(c, tmp_path).ok, c["accounts"]["LILFISH"]

    e = make(profiles, 4527.0)
    e.on_tick_or_bar(utc(2027, 1, 4), 5027.0, 5027.0)
    e.on_tick_or_bar(utc(2027, 1, 5), 5200.0, 5200.0)
    c = copy.deepcopy(profiles)
    c["accounts"]["LILFISH"]["risk_config"]["current_floor_usd"] = 4600.0
    assert any(w.name == "floor_seed:LILFISH" for w in check(c, tmp_path).warnings)

    path.write_text("{corrupt")
    assert not check(profiles, tmp_path).ok
    with pytest.raises(ValueError):
        make(profiles, 4527.0)
    assert path.read_text() == "{corrupt"


def test_lilfish_yaml_fallback_parser():
    path = ROOT / "config" / "account_profiles.yaml"
    assert load_account_profiles(path) == _parse_subset(path.read_text())
