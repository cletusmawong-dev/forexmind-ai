"""Unit tests for lot_sizing, LilfishRiskEngine, and PropPassRiskEngine."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from risk.lot_sizing import DEFAULT_SYMBOL_SPECS, SymbolSpec, calculate_lots
from risk.risk_engine_lilfish import (
    LilfishAccountState,
    LilfishRiskConfig,
    LilfishRiskEngine,
    OpenOrderRisk,
    has_crossed_daily_reset,
)
from risk.risk_engine_prop import PropOpenPosition, PropPassRiskEngine, PropRiskConfig


def test_lot_sizing_recomputes_after_stop_level_adjustment():
    spec = SymbolSpec("XAUUSD", "XAUUSD", tick_size=0.01, tick_value=1.0, contract_size=100.0, lot_min=0.01, lot_step=0.01, stops_level_px=2.0)
    # Raw stop distance = 0.50 (< 2.0 * 1.15 = 2.30), so SL gets pushed out to 2.30
    res = calculate_lots(risk_usd=30.0, entry_price=2650.0, stop_price=2649.50, direction="BUY", spec=spec)
    assert res.allow is True
    assert res.sl_was_adjusted is True
    assert abs(res.adjusted_sl - (2650.0 - 2.30)) < 1e-6
    # Loss per 1.0 lot at 2.30 dist = $230 -> $30 / $230 = 0.1304 -> rounded DOWN to 0.13
    assert res.lots == 0.13
    assert res.effective_risk_usd <= 30.0


def test_lot_sizing_rounds_down_and_skips_gt_20pct_min_lot():
    spec = SymbolSpec("XAUUSD", "XAUUSD", tick_size=0.01, tick_value=1.0, contract_size=100.0, lot_min=0.01, lot_step=0.01)
    # Wide stop of 40.0 -> 0.01 lot risks $40 -> exceeds $30 by 33% (> 20%) -> MUST SKIP
    res_skip = calculate_lots(risk_usd=30.0, entry_price=2650.0, stop_price=2610.0, direction="BUY", spec=spec)
    assert res_skip.allow is False
    assert "min_lot_exceeds_risk" in res_skip.reason

    # Stop of 35.0 -> 0.01 lot risks $35 -> exceeds $30 by 16.7% (<= 20%) -> ALLOWED at 0.01
    res_ok = calculate_lots(risk_usd=30.0, entry_price=2650.0, stop_price=2615.0, direction="BUY", spec=spec)
    assert res_ok.allow is True
    assert res_ok.lots == 0.01


def test_lilfish_sizing_ladder_and_caps():
    eng = LilfishRiskEngine(LilfishRiskConfig(drawdown_type="static"))  # retained Blue Guardian funded rules
    xau = DEFAULT_SYMBOL_SPECS["XAUUSD"]
    us100 = DEFAULT_SYMBOL_SPECS["US100"]

    # Tier 1: equity < $5,000 -> $15/trade, max 3 open
    assert eng.current_tier(4980.0) == (15.0, 3)
    # Tier 2: $5,000 <= equity <= $5,250 -> $30/trade, max 3 open (current Aqua live $5,027)
    assert eng.current_tier(5027.0) == (30.0, 3)
    # Tier 3: equity > $5,250 -> $40/trade, max 2 open
    assert eng.current_tier(5260.0) == (40.0, 2)

    st = LilfishAccountState(balance=5027.0, equity=5027.0, daily_ref_equity=5027.0)
    d = eng.evaluate_entry(st, "XAUUSD", "strategy_s2b_xau_usdjpy_h1_1to2", 2650.0, 2645.0, "BUY", xau)
    assert d.allow is True and d.risk_usd == 30.0 and d.lots == 0.06

    # 3 open at $30 = $90 -> 4th blocked
    st_full = LilfishAccountState(
        balance=5027.0, equity=5027.0, daily_ref_equity=5027.0,
        open_orders=(
            OpenOrderRisk("XAUUSD", "s2b", 30.0),
            OpenOrderRisk("USDJPY", "s2b", 30.0),
            OpenOrderRisk("US100", "us100", 30.0),
        ),
    )
    d_full = eng.evaluate_entry(st_full, "EURUSD", "s", 1.08, 1.075, "BUY", DEFAULT_SYMBOL_SPECS["EURUSD"])
    assert d_full.allow is False and d_full.reason == "max_open_trades_reached"

    # Tier 3 ($40/trade): 2 open = $80 -> 3rd blocked by max_open=2
    st_t3 = LilfishAccountState(
        balance=5300.0, equity=5300.0, daily_ref_equity=5300.0,
        open_orders=(OpenOrderRisk("XAUUSD", "s2b", 40.0), OpenOrderRisk("USDJPY", "s2b", 40.0)),
    )
    d_t3 = eng.evaluate_entry(st_t3, "US100", "us100", 21000.0, 20980.0, "BUY", us100)
    assert d_t3.allow is False and d_t3.reason == "max_open_trades_reached"


def test_lilfish_daily_stop_and_floating_guard():
    eng = LilfishRiskEngine(LilfishRiskConfig(drawdown_type="static"))  # retained Blue Guardian funded rules
    xau = DEFAULT_SYMBOL_SPECS["XAUUSD"]

    # Daily stop at -$150
    st_daily = LilfishAccountState(balance=4870.0, equity=4870.0, daily_ref_equity=5020.0, day_realized_pnl_usd=-150.0)
    d = eng.evaluate_entry(st_daily, "XAUUSD", "s2b", 2650.0, 2645.0, "BUY", xau)
    assert d.allow is False and d.reason == "daily_stop_reached"

    # Floating loss $91 -> BLOCK_NEW
    st_blk = LilfishAccountState(
        balance=5027.0, equity=4936.0, daily_ref_equity=5027.0,
        open_orders=(OpenOrderRisk("US100", "us100", 30.0, floating_pnl_usd=-91.0),),
    )
    assert eng.check_floating_guard(st_blk).action == "BLOCK_NEW"

    # Floating loss $96 -> EMERGENCY_FLATTEN
    st_flt = LilfishAccountState(
        balance=5027.0, equity=4931.0, daily_ref_equity=5027.0,
        open_orders=(OpenOrderRisk("US100", "us100", 30.0, floating_pnl_usd=-96.0),),
    )
    assert eng.check_floating_guard(st_flt).action == "EMERGENCY_FLATTEN"


def test_daily_reset_dst_boundaries():
    # Aqua 00:00 UTC reset
    t1 = datetime(2026, 7, 1, 23, 55, tzinfo=timezone.utc)
    t2 = datetime(2026, 7, 2, 0, 5, tzinfo=timezone.utc)
    c1, b1 = has_crossed_daily_reset(None, t1, "UTC", 0, 0)
    assert c1 is True
    c2, _ = has_crossed_daily_reset(b1, t2, "UTC", 0, 0)
    assert c2 is True

    # Blue Guardian 17:00 America/New_York in summer (EDT = UTC-4 -> 21:00 UTC)
    ny_before = datetime(2026, 7, 1, 20, 55, tzinfo=timezone.utc)
    ny_after = datetime(2026, 7, 1, 21, 5, tzinfo=timezone.utc)
    _, b_ny = has_crossed_daily_reset(None, ny_before, "America/New_York", 17, 0)
    crossed_ny, _ = has_crossed_daily_reset(b_ny, ny_after, "America/New_York", 17, 0)
    assert crossed_ny is True


def test_prop_pass_phase_machine_target_lock_minday_and_funded_handoff(tmp_path: Path):
    state_file = tmp_path / "prop_state.json"
    eng = PropPassRiskEngine(PropRiskConfig(mode="winner"), state_path=state_file)
    eur = DEFAULT_SYMBOL_SPECS["EURUSD"]
    xau = DEFAULT_SYMBOL_SPECS["XAUUSD"]

    # Phase 1 normal -> $55
    d1 = eng.evaluate_entry(5000.0, 5000.0, (), "EURUSD", "abo", 1.0850, 1.0820, "BUY", eur)
    assert d1.allow is True and d1.risk_usd == 55.0
    assert eng.active_strategy_profile() == "PROP_PASS_5MKT"

    # Phase 1 near target ($5,350, remaining=$50 -> 0.80*50=$40, Target-Lock -> $40)
    d_lock = eng.evaluate_entry(5350.0, 5350.0, (), "EURUSD", "abo", 1.0850, 1.0820, "BUY", eur)
    assert d_lock.allow is True and d_lock.risk_usd == 40.0

    # Target hit ($5,410) with only 2 profitable days -> Min-Day mode ($35)
    eng.phase.profitable_days_ge_25 = 2
    eng.phase.today_counted_profitable = False
    d_md = eng.evaluate_entry(5410.0, 5410.0, (), "EURUSD", "abo", 1.0850, 1.0820, "BUY", eur)
    assert d_md.allow is True and d_md.risk_usd == 35.0

    # Record $30 win today -> 3rd profitable day -> Phase 1 COMPLETE -> blocks new trades
    eng.record_closed_trade(30.0, 5440.0)
    assert eng.phase.profitable_days_ge_25 == 3
    assert eng.phase.phase_complete is True
    d_done = eng.evaluate_entry(5440.0, 5440.0, (), "EURUSD", "abo", 1.0850, 1.0820, "BUY", eur)
    assert d_done.allow is False and d_done.reason == "phase_target_and_min_days_reached"

    # Advance to Phase 2 -> Sprint $70/trade
    eng.advance_stage(new_starting_balance=5000.0)
    assert eng.phase.stage == "phase2"
    d2 = eng.evaluate_entry(5000.0, 5000.0, (), "XAUUSD", "r16", 2650.0, 2640.0, "BUY", xau)
    assert d2.allow is True and d2.risk_usd == 70.0

    # Advance to Funded -> auto-switches to LILFISH rules ($30 at $5,000, $90 open cap, BG 2-min min hold)
    eng.advance_stage(new_starting_balance=5000.0)
    assert eng.phase.stage == "funded"
    assert eng.active_strategy_profile() == "LILFISH"
    df = eng.evaluate_entry(5000.0, 5000.0, (), "XAUUSD", "s2b", 2650.0, 2645.0, "BUY", xau)
    assert df.allow is True and df.risk_usd == 30.0

    # Verify disk persistence across restart
    eng2 = PropPassRiskEngine(PropRiskConfig(mode="winner"), state_path=state_file)
    assert eng2.phase.stage == "funded"
    assert eng2.active_strategy_profile() == "LILFISH"
