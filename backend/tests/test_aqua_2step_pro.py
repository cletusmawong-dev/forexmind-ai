"""Aqua Funded 2 Step Pro profile, YAML loading and startup validation tests."""
from __future__ import annotations

import copy
from datetime import datetime, timezone
from pathlib import Path

import pytest

from execution.startup_self_check import run_startup_self_check
from risk.lot_sizing import DEFAULT_SYMBOL_SPECS
from risk.profile_loader import _parse_subset, load_account_profiles
from risk.risk_engine_prop import PropOpenPosition, PropPassRiskEngine, PropRiskConfig

ROOT = Path(__file__).resolve().parents[1]
XAU = DEFAULT_SYMBOL_SPECS["XAUUSD"]
EUR = DEFAULT_SYMBOL_SPECS["EURUSD"]


def buy(eng, balance=5000.0, equity=None, open_positions=(), symbol="XAUUSD"):
    eq = balance if equity is None else equity
    if symbol == "EURUSD":
        return eng.evaluate_entry(balance, eq, open_positions, "EURUSD", "abo", 1.0850, 1.0820, "BUY", EUR)
    if symbol == "US100":
        return eng.evaluate_entry(balance, eq, open_positions, "US100", "r15", 21000.0, 20990.0, "BUY",
                                  DEFAULT_SYMBOL_SPECS["US100"])
    return eng.evaluate_entry(balance, eq, open_positions, "XAUUSD", "s", 2650.0, 2645.0, "BUY", XAU)


def utc(*args):
    return datetime(*args, tzinfo=timezone.utc)


def aqua(tmp_path=None):
    path = tmp_path / "aqua.json" if tmp_path is not None else None
    return PropPassRiskEngine(PropRiskConfig(firm="aqua_2step_pro", account_name="PROP_PASS_AQUA"), state_path=path)


def test_aqua_targets_sizing_target_lock_and_no_min_days(tmp_path):
    e = aqua(tmp_path)
    assert e.phase.stage == "phase1"
    assert e.target_usd() == 500.0                    # 10%
    assert buy(e).risk_usd == 55.0

    # $5,400 would pass Blue Guardian, but Aqua Phase 1 still needs $100.
    d = buy(e, 5400.0)
    assert d.allow and d.risk_usd == 55.0

    # Remaining $50 -> target lock 0.8 * 50 = $40.
    d = buy(e, 5450.0)
    assert d.allow and d.risk_usd == 40.0

    # No minimum trading days: reaching +$500 on the first day completes Phase 1.
    e.record_closed_trade(500.0, 5500.0, closed_at_utc=utc(2027, 1, 4, 12))
    assert e.phase.phase_complete
    d = buy(e, 5500.0)
    assert not d.allow and d.reason == "phase_target_and_min_days_reached"

    e.advance_stage(now_utc=utc(2027, 1, 5))
    assert e.phase.stage == "phase2"
    assert e.target_usd() == 250.0                    # 5%
    assert not e.phase.phase_complete
    assert buy(e).risk_usd == 70.0

    d = buy(e, 5200.0)                                # $5,200 would pass BG Phase 2
    assert d.allow and d.risk_usd == 40.0
    assert not e.phase.phase_complete

    e.record_closed_trade(50.0, 5250.0, closed_at_utc=utc(2027, 1, 5, 12))
    assert e.phase.phase_complete
    assert e.advance_stage(now_utc=utc(2027, 1, 6)) == "funded"
    restored = aqua(tmp_path)
    assert restored.phase.stage == "funded"
    assert restored.active_strategy_profile() == "LILFISH"


def test_aqua_utc_reset_daily_limit_and_trailing_floor(tmp_path):
    e = aqua(tmp_path)
    e.on_tick_or_bar(utc(2027, 1, 4, 20, 0), 5000.0, 5000.0)
    assert e.current_floors() == (4500.0, 4750.0)

    # 22:00 UTC winter is Blue Guardian's 17:00 New York reset; Aqua must not reset.
    e.record_closed_trade(100.0, 5100.0)
    assert e.on_tick_or_bar(utc(2027, 1, 4, 22, 1), 5100.0, 5100.0) is False
    assert e.phase.today_closed_pnl_usd == 100.0

    # 00:00 UTC: use the higher of balance and equity.
    assert e.on_tick_or_bar(utc(2027, 1, 5, 0, 0), 5100.0, 5200.0) is True
    assert e.phase.daily_ref == 5200.0
    assert e.phase.today_closed_pnl_usd == 0.0
    assert e.current_floors() == pytest.approx((4700.0, 4940.0))

    # Intraday high does not move the trailing floor.
    e.on_tick_or_bar(utc(2027, 1, 5, 10, 0), 5400.0, 5400.0)
    assert e.current_floors()[0] == 4700.0

    # A lower next-day reference never lowers the trailing floor.
    e.on_tick_or_bar(utc(2027, 1, 6, 0, 0), 4950.0, 4900.0)
    floor, daily = e.current_floors()
    assert floor == 4700.0
    assert daily == pytest.approx(4950.0 * 0.95)

    restored = aqua(tmp_path)
    assert restored.current_floors() == pytest.approx((4700.0, 4950.0 * 0.95))
    g = restored.check_floating_guard(4710.0, 4710.0, ())
    assert g.action == "EMERGENCY_FLATTEN"

    # New phase starts with a fresh floor.
    restored.advance_stage()
    assert restored.current_floors()[0] == 4500.0


def test_aqua_challenge_daily_and_open_risk_caps():
    e = aqua()
    assert e.cfg.daily_risk_cap_usd == 225.0
    assert e.cfg.challenge_floating_cap_usd is None   # WaveStop is funded-only officially

    # Three $55 positions: daily budget leaves room for a reduced fourth trade.
    positions = (
        PropOpenPosition("EURUSD", "abo", 55.0, 10.0),
        PropOpenPosition("US100", "r15", 55.0, 10.0),
        PropOpenPosition("BTCUSD", "r15", 55.0, 10.0),
    )
    d = buy(e, open_positions=positions)
    assert d.allow and 15.0 <= d.risk_usd <= 55.0
    assert 1.05 * (165.0 + d.effective_risk_usd) <= 225.0 + 0.01

    # Realised loss of $215 exhausts the daily budget.
    d = buy(e, 4785.0)
    assert not d.allow and d.reason == "daily_risk_budget_exhausted"

    # Per-symbol cap.
    d = buy(e, open_positions=(PropOpenPosition("XAUUSD", "s", 55.0, 10.0),))
    assert not d.allow and d.reason == "max_per_symbol_reached"

    # Combined open risk cannot push the account through the trailing floor.
    e.phase.daily_ref_5pm_ny = 4580.0
    d = buy(e, 4580.0, open_positions=())
    assert d.allow and d.risk_usd <= 55.0
    e.phase.trailing_floor_usd = 4900.0
    e.phase.daily_ref_5pm_ny = 4950.0
    d = buy(e, 4950.0, open_positions=(PropOpenPosition("EURUSD", "abo", 30.0, 10.0),))
    assert not d.allow or d.risk_usd + 30.0 <= 50.0


def test_aqua_optional_challenge_floating_cap():
    cfg = load_account_profiles(ROOT / "config" / "account_profiles.yaml")
    acct = copy.deepcopy(cfg["accounts"]["PROP_PASS_AQUA"])
    acct["risk_config"]["enforce_floating_cap_in_challenge"] = True
    acct["phase_state_file"] = None
    e = PropPassRiskEngine.from_account_profile("PROP_PASS_AQUA", acct)
    assert buy(e).risk_usd == 55.0
    d = buy(e, open_positions=(PropOpenPosition("EURUSD", "abo", 55.0, 10.0),))
    assert d.allow and d.risk_usd == 35.0
    d = buy(e, open_positions=(
        PropOpenPosition("EURUSD", "abo", 45.0, 10.0),
        PropOpenPosition("US100", "r15", 45.0, 10.0),
    ))
    assert not d.allow
    g = e.check_floating_guard(5000.0, 4904.0, (PropOpenPosition("EURUSD", "abo", 55.0, 10.0, -96.0),))
    assert g.action == "EMERGENCY_FLATTEN"


def test_aqua_funded_switches_to_lilfish_with_trailing_floor(tmp_path):
    e = aqua(tmp_path)
    e.advance_stage()
    e.advance_stage(now_utc=utc(2027, 1, 4, 8))
    e.on_tick_or_bar(utc(2027, 1, 4, 8), 5000.0, 5000.0)

    acct = load_account_profiles(ROOT / "config" / "account_profiles.yaml")["accounts"]["PROP_PASS_AQUA"]
    assert e.active_strategy_profile() == "LILFISH"
    assert e.active_strategy_ids(acct) == [
        "strategy_us100_aplus_morning_k17", "strategy_s2b_xau_usdjpy_h1_1to2"
    ]
    lf = e.funded_lilfish.cfg
    assert lf.static_floor_usd == 4500.0
    assert lf.daily_stop_usd == -150.0
    assert lf.broker_daily_loss_usd == 250.0
    assert (lf.daily_reset_tz, lf.daily_reset_hour) == ("UTC", 0)
    assert lf.open_risk_cap_usd == 90.0
    assert e.min_hold_seconds() == 120

    # Same cushion ladder as live LILFISH; floor is $4,500.
    assert e.funded_lilfish.trailing
    assert buy(e, 4900.0).risk_usd == 30.0
    e.phase.daily_ref_5pm_ny = 4799.0
    assert buy(e, 4799.0).risk_usd == 15.0
    e.phase.daily_ref_5pm_ny = 5000.0
    assert buy(e, 5027.0).risk_usd == 40.0

    full = tuple(PropOpenPosition(sym, "s", 30.0, 10.0) for sym in ("EURUSD", "US100", "BTCUSD"))
    assert not buy(e, 5000.0, open_positions=full).allow
    d = buy(e, 4850.0)
    assert not d.allow and d.reason == "daily_stop_reached"

    assert e.check_floating_guard(5000.0, 4910.0, ()).action == "BLOCK_NEW"
    assert e.check_floating_guard(5000.0, 4905.0, ()).action == "EMERGENCY_FLATTEN"

    e.on_tick_or_bar(utc(2027, 1, 5, 0), 5200.0, 5200.0)
    assert e.funded_lilfish.cfg.static_floor_usd == 4700.0
    e.record_closed_trade(80.0, 5280.0, closed_at_utc=utc(2027, 1, 5, 10))
    e.record_closed_trade(40.0, 5320.0, closed_at_utc=utc(2027, 1, 6, 10))
    st = e.funded_reward_status()
    assert not st["consistency_ok"] and not st["eligible"]
    e.record_closed_trade(50.0, 5370.0, closed_at_utc=utc(2027, 1, 7, 10))
    st = e.funded_reward_status()
    assert st["qualifying_days"] == 3 and st["consistency_ok"] and st["eligible"]
    e.record_reward_paid()
    assert aqua(tmp_path).funded_reward_status()["qualifying_days"] == 0


def test_profile_yaml_and_startup_validation(tmp_path):
    path = ROOT / "config" / "account_profiles.yaml"
    cfg = load_account_profiles(path)
    assert cfg == _parse_subset(path.read_text())
    accounts = cfg["accounts"]
    assert set(accounts) == {"LILFISH", "PROP_PASS", "PROP_PASS_AQUA"}
    assert accounts["PROP_PASS"]["firm"] == "blue_guardian"
    assert accounts["PROP_PASS_AQUA"]["firm"] == "aqua_2step_pro"

    for name, a in accounts.items():
        for key in ("phase_state_file", "risk_state_file", "trade_manager_state_file"):
            if key in a:
                a[key] = str(tmp_path / f"{name}_{key}.json")

    registered = {s for a in accounts.values() for s in
                  a.get("strategy_ids", []) + a.get("challenge_strategy_ids", []) + a.get("funded_strategy_ids", [])}

    def check(c):
        return run_startup_self_check(c, registered, DEFAULT_SYMBOL_SPECS, tmp_path / "state")

    rep = check(cfg)
    assert rep.ok, rep.errors

    # Aqua can be the only enabled prop account.
    c = copy.deepcopy(cfg)
    c["accounts"]["PROP_PASS"]["enabled"] = False
    c["accounts"]["PROP_PASS_AQUA"]["enabled"] = True
    assert check(c).ok, check(c).errors
    eng = PropPassRiskEngine.from_account_profile("PROP_PASS_AQUA", c["accounts"]["PROP_PASS_AQUA"])
    assert eng.cfg.firm == "aqua_2step_pro"

    # Unknown or missing firm, conflicting values, mismatched broker.
    for mutate in (
        lambda a: a.update(firm="unknown"),
        lambda a: a.pop("firm"),
        lambda a: a["risk_config"].update(daily_reset_tz="America/New_York"),
        lambda a: a.update(broker="BlueGuardian"),
    ):
        c = copy.deepcopy(cfg)
        mutate(c["accounts"]["PROP_PASS_AQUA"])
        rep = check(c)
        assert not rep.ok
        assert any(x.name == "firm:PROP_PASS_AQUA" for x in rep.errors)

    # Shared state files are rejected (the shipped config runs PROP_PASS_AQUA,
    # owner 2026-12-31 - enable PROP_PASS too so the duplicate is checked).
    c = copy.deepcopy(cfg)
    c["accounts"]["PROP_PASS_AQUA"]["enabled"] = True
    c["accounts"]["PROP_PASS"]["enabled"] = True
    c["accounts"]["PROP_PASS_AQUA"]["phase_state_file"] = c["accounts"]["PROP_PASS"]["phase_state_file"]
    assert not check(c).ok

    # Minimal account block: the firm table supplies all rules.
    minimal = copy.deepcopy(cfg["accounts"]["PROP_PASS_AQUA"])
    minimal["risk_config"] = {"mode": "winner"}
    minimal.pop("funded_constraints")
    e = PropPassRiskEngine.from_account_profile("PROP_PASS_AQUA", minimal)
    assert e.cfg.phase1_target_usd == 500.0


def test_saved_state_cannot_be_reused_by_another_firm(tmp_path):
    path = tmp_path / "shared.json"
    bg = PropPassRiskEngine(PropRiskConfig(), state_path=path)
    bg.on_tick_or_bar(utc(2027, 1, 4), 5000.0, 5000.0)
    with pytest.raises(ValueError):
        PropPassRiskEngine(PropRiskConfig(firm="aqua_2step_pro"), state_path=path)
