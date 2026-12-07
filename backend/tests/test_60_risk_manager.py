"""Challenge rule engine. Pure verdicts, plus the entry gate's fail-closed
path when the bridge cannot be read.
"""
from datetime import datetime, timezone

import pytest

from app.risk import manager as R


SPEC = {
    "trade_tick_value": 1.0,
    "trade_tick_size": 0.0001,
    "volume_step": 0.01,
    "volume_min": 0.01,
    "volume_max": 50.0,
}


def rules(**kw):
    base = R.default_rules()
    base["enabled"] = True
    base.update(kw)
    return R.normalize_rules(base)


def snap(**kw):
    base = {
        "equity": 5000.0,
        "balance": 5000.0,
        "day_start_equity": 5000.0,
        "day_start_balance": 5000.0,
        "peak_equity": 5000.0,
        "positions": [],
        "consecutive_losses": 0,
        "news_blackout": False,
        "locked": False,
        "total_profit": 0.0,
        "best_day_profit": 0.0,
        "today_profit": 0.0,
        "trading_days": 1,
    }
    base.update(kw)
    return base


def order(**kw):
    base = {"symbol": "EURUSD", "lots": 0.10, "sl_distance": 0.0020,
            "spec": SPEC, "spread_pips": 0.8}
    base.update(kw)
    return base


def test_defaults_match_the_5k_challenge():
    r = R.default_rules()
    assert r["daily_loss_usd"] == 250
    assert r["max_dd_usd"] == 500
    assert r["risk_pct"] == 1
    assert r["enabled"] is False


def test_presets_are_editable_starting_points():
    aqua = R.apply_preset("aqua")
    assert aqua["daily_basis"] == "equity"
    assert aqua["max_dd_type"] == "static"
    assert aqua["phase_targets"]["phase1"] == 400
    goat = R.apply_preset("goat")
    assert goat["max_dd_type"] == "trailing"
    assert goat["daily_basis"] == "balance"
    assert goat["min_trading_days"] == 3
    # a saved override survives a re-normalize
    edited = R.normalize_rules({**aqua, "daily_loss_usd": 200, "enabled": True})
    assert edited["daily_loss_usd"] == 200
    assert edited["enabled"] is True


def test_corrupt_limit_does_not_widen():
    r = R.normalize_rules({"enabled": True, "daily_loss_usd": "nope", "max_dd_usd": -5})
    assert r["daily_loss_usd"] == 250
    assert r["max_dd_usd"] == 500


def test_trading_day_respects_reset_and_timezone():
    # 21:30 UTC is 16:30 in New York (EST, December). Reset 17:00 -> still yesterday.
    now = datetime(2026, 12, 7, 21, 30, tzinfo=timezone.utc)
    assert R.trading_day(now, "America/New_York", "17:00") == "2026-12-06"
    assert R.trading_day(now, "America/New_York", "16:00") == "2026-12-07"
    with pytest.raises(ValueError):
        R.trading_day(now, "Not/AZone", "00:00")


def test_day_mark_opens_once_per_challenge_day():
    now = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)
    r = rules()
    first = R.day_mark({}, 5100, 5000, now, r)
    assert first["fresh"] and first["day_start_equity"] == 5100
    later = R.day_mark({"challenge_day_mark": first["mark"], "challenge_peak_equity": 5100},
                       4900, 5000, now, r)
    assert later["fresh"] is False
    assert later["day_start_equity"] == 5100
    assert later["peak"] == 5100


def test_clean_account_sizes_inside_one_percent():
    v = R.evaluate_entry(rules(), snap(), order(lots=5.0))
    assert v["allowed"] and v["governed"]
    # 1% of 5000 = $50. 20 pips at $1/pip/lot is $20 per lot -> 2.50 lots.
    assert v["lots"] == pytest.approx(2.50)
    assert v["risk_usd"] == pytest.approx(50.0)


def test_size_rounds_down_to_the_volume_step():
    lots = R.size_lots(49.0, 0.0020, SPEC)  # 0.49 exactly? 49/10 = 4.9? wait
    # per lot = 0.0020/0.0001 * 1 = $20. 49/20 = 2.45 -> step 0.01 -> 2.45
    assert lots == pytest.approx(2.45)
    odd = R.size_lots(10.0, 0.0030, {**SPEC, "volume_step": 0.01})
    # per lot = 30. 10/30 = 0.333 -> 0.33
    assert odd == pytest.approx(0.33)


def test_missing_specs_refuse():
    v = R.evaluate_entry(rules(), snap(), order(spec={}))
    assert v["allowed"] is False
    assert v["code"] == "SPECS"


def test_daily_buffer_caps_the_trade():
    # $40 of the $250 already used. Warning is 80% ($200), so this still trades,
    # but the safety margin (15%) and the open risk shrink the room.
    v = R.evaluate_entry(
        rules(),
        snap(equity=4960, day_start_equity=5000,
             positions=[{"symbol": "GBPUSD", "risk_usd": 30}]),
        order(lots=5),
    )
    assert v["allowed"]
    # Open USD risk and the 15% margin leave more than 1% of balance,
    # so the 1% cap ($50 on the $5,000 balance) is what binds.
    assert v["risk_usd"] <= 50.01


def test_warning_band_blocks_new_trades():
    v = R.evaluate_entry(rules(), snap(equity=4800, day_start_equity=5000), order())
    assert v["code"] == "BUFFER_WARN"
    assert v["lots"] == 0


def test_hard_daily_and_max_dd():
    daily = R.evaluate_entry(rules(), snap(equity=4700, day_start_equity=5000), order())
    assert daily["code"] == "DAILY_LIMIT"
    static = R.evaluate_entry(
        rules(), snap(equity=4400, day_start_equity=4400), order())
    assert static["code"] == "MAX_DD"
    trail = R.evaluate_entry(
        rules(max_dd_type="trailing"),
        snap(equity=4600, day_start_equity=4600, peak_equity=5200),
        order(),
    )
    # peak 5200 - equity 4600 = 600 > 500
    assert trail["code"] == "MAX_DD"


def test_missing_day_start_fails_closed():
    v = R.evaluate_entry(rules(), snap(day_start_equity=None), order())
    assert v["allowed"] is False
    assert v["code"] == "UNREADABLE"


def test_engine_exception_fails_closed():
    v = R.evaluate_entry(rules(), None, order())
    assert v["allowed"] is False


def test_disabled_engine_does_not_interfere():
    v = R.evaluate_entry(R.default_rules(), snap(equity=1, day_start_equity=None), order())
    assert v["governed"] is False and v["allowed"] is True


def test_positions_spread_news_and_cooldown():
    assert R.evaluate_entry(rules(), snap(positions=[{}, {}, {}]), order())["code"] == "MAX_POSITIONS"
    assert R.evaluate_entry(rules(), snap(), order(spread_pips=8))["code"] == "SPREAD"
    assert R.evaluate_entry(rules(), snap(news_blackout=True), order())["code"] == "NEWS"
    assert R.evaluate_entry(rules(), snap(news_blackout=None), order())["allowed"]
    assert R.evaluate_entry(rules(), snap(consecutive_losses=3), order())["code"] == "LOSS_COOLDOWN"


def test_usd_exposure_cap():
    v = R.evaluate_entry(
        rules(max_usd_exposure=20, risk_pct=5),
        snap(positions=[{"symbol": "USDJPY", "risk_usd": 18}]),
        order(lots=0.2),
    )
    assert v["code"] == "EXPOSURE"


def test_unpriced_open_risk_fails_closed():
    v = R.evaluate_entry(
        rules(),
        snap(positions=[{"symbol": "EURUSD", "risk_usd": None}]),
        order(),
    )
    assert v["code"] == "EXPOSURE"


def test_consistency_rule():
    blocked = R.evaluate_entry(
        rules(consistency_enabled=True, consistency_pct=30),
        snap(total_profit=100, best_day_profit=80, today_profit=80),
        order(tp_distance=0.0040),
    )
    assert blocked["code"] == "CONSISTENCY"
    missing = R.evaluate_entry(
        rules(consistency_enabled=True),
        snap(total_profit=None),
        order(),
    )
    assert missing["code"] == "CONSISTENCY"


def test_guard_hard_locks_without_closing_on_a_bad_read():
    hard = R.guard_action(rules(), snap(equity=4700, day_start_equity=5000))
    assert hard["close_all"] and hard["lock"] and hard["block_entries"]
    blind = R.guard_action(rules(), {"equity": None})
    assert blind["block_entries"] and blind["close_all"] is False
    off = R.guard_action(R.default_rules(), snap())
    assert off["governed"] is False


def test_locked_day_blocks():
    v = R.evaluate_entry(rules(), snap(locked=True), order())
    assert v["code"] == "LOCKED"


def test_entry_gate_refuses_when_the_bridge_cannot_answer(monkeypatch):
    from app.risk import runtime

    class Acct:
        pass

    monkeypatch.setattr(
        "app.api.routes_accounts.active_account",
        lambda uid: {"id": "a1", "challenge_rules": {"enabled": True}},
    )

    def boom(*a, **k):
        raise RuntimeError("bridge down")

    monkeypatch.setattr("app.execution.mt5.bridge_get", boom)
    with pytest.raises(RuntimeError):
        runtime.snapshot("u1", {"id": "a1", "challenge_rules": {"enabled": True}}, market="EURUSD")
    with pytest.raises(RuntimeError):
        runtime.apply_entry_cap("u1", "EURUSD", 0.1, 0.002)


def test_entry_gate_off_does_not_call_the_bridge(monkeypatch):
    from app.risk import runtime
    monkeypatch.setattr(
        "app.api.routes_accounts.active_account",
        lambda uid: {"id": "a1"},
    )

    def boom(*a, **k):
        raise AssertionError("bridge should not be touched")

    monkeypatch.setattr("app.execution.mt5.bridge_get", boom)
    out = runtime.apply_entry_cap("u1", "EURUSD", 0.1, 0.002)
    assert out["governed"] is False and out["allowed"] is True
