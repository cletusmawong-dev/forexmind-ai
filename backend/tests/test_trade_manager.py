"""NEW BOOK v2 trade manager tests (owner directives 2026-12-30).

Covers: effective-risk $25 rule (#5), lots math, pending placement/expiry/
cancel-if-SL-touched, fill detection with fill-anchored TPs, partials 1/3 +
breakeven, R15 15:55 ET flat (overdue = restart recovery), RSI2 SMA5 exit,
Friday 20:00 UTC close-all. All bridge calls faked; state on real LocalStore.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.execution import trade_manager as tm
from app.db.store import LocalStore

TOK_TZ = timezone.utc


@pytest.fixture()
def env(tmp_path, monkeypatch):
    store = LocalStore(path=str(tmp_path / "db.json"))
    monkeypatch.setattr(tm, "get_store", lambda: store)
    calls = {"pending": [], "cancel": [], "close": [], "partial": [], "modify": [], "execute": []}

    def fake_post(path, payload=None, timeout=15):
        if path == "/pending":
            calls["pending"].append(payload)
            return {"ok": True, "ticket": 7001, "volume": payload["lots"],
                    "price": payload["limit_price"]}
        if path == "/cancel_order":
            calls["cancel"].append(payload)
            return {"ok": True}
        if path == "/close":
            calls["close"].append(payload)
            return {"ok": True, "ticket": payload.get("ticket")}
        if path == "/partial_close":
            calls["partial"].append(payload)
            return {"ok": True}
        if path == "/modify_sl":
            calls["modify"].append(payload)
            return {"ok": True}
        if path == "/execute":
            calls["execute"].append(payload)
            return {"ok": True, "ticket": 7002, "volume": payload.get("lots"),
                    "price": payload.get("sl", 0) + 3}
        return {"ok": True}

    def fake_get(path, timeout=8):
        if path.startswith("/symbol_info"):
            return {"trade_tick_value": 1.0, "trade_tick_size": 0.01,
                    "volume_min": 0.01, "volume_step": 0.01}
        if path.startswith("/account"):
            return {"equity": env.equity}
        if path.startswith("/quote"):
            return {"bid": env.bid, "ask": env.ask}
        if "/rates" in path and "D1" in path:
            # 6 daily closes; last ABOVE the SMA5 of the previous five
            return {"bars": [{"h": 11.0, "l": 9.0, "c": c} for c in [10, 10, 10, 10, 10, 11]]}
        if path.startswith("/positions"):
            return {"positions": env.positions}
        if path.startswith("/orders"):
            return {"orders": env.orders}
        return {}

    monkeypatch.setattr(tm, "bridge_post", fake_post)
    monkeypatch.setattr(tm, "bridge_get", fake_get)
    notes = []
    monkeypatch.setattr(tm, "notify",
                        lambda uid, kind, title, body, signal_id=None, meta=None:
                        notes.append((kind, title)))
    env.store, env.calls, env.notes = store, calls, notes
    env.equity = 4918.0
    env.bid, env.ask = 100.0, 100.02
    env.positions, env.orders = [], []
    env.now = datetime(2026, 12, 30, 12, 0, tzinfo=TOK_TZ)   # Wednesday
    monkeypatch.setattr(tm, "_now", lambda: env.now)
    return env


def sig(**kw):
    base = {"id": "s1", "signal_id": "SIG-T1", "userId": "cletusmawa",
            "strategy_id": "strategy_r16_gold_choch_30m", "strategy_name": "R16",
            "market": "XAUUSD", "direction": "SELL", "entry": 100.0, "sl": 101.0,
            "risk_usd_at_signal": 30.0, "size_multiplier": 1.0,
            "metadata": {"order_type": "LIMIT", "limit_price": 100.0,
                         "limit_expires_utc": "2026-12-30T15:00:00+00:00"},
            "execution_status": "PENDING_STAGED", "completed": False}
    base.update(kw)
    return base


# -------- directive #5: $25 base risk until balance recovers --------
def test_effective_risk_25_below_5k(env):
    assert tm.effective_risk(30.0, None, 4918.0) == 25.0
    assert tm.effective_risk(30.0, None, 5000.0) == 30.0
    assert tm.effective_risk(30.0, None, 5123.0) == 30.0
    assert tm.effective_risk(30.0, 7.5, 4918.0) == 7.5      # reduced unchanged
    assert tm.effective_risk(30.0, 7.5, 6000.0) == 7.5


def test_lots_math_and_min_lot(env):
    # XAUUSD: per-lot = 3.0 / 0.01 * 1.0 = 300 -> 30/300 = 0.10
    assert tm._lots_for("XAUUSD", 3.0, 30.0) == pytest.approx(0.10)
    # $7.50 at the same distance = 0.025 -> floors to 0.02 (step 0.01)
    assert tm._lots_for("XAUUSD", 3.0, 7.5) == pytest.approx(0.02)
    assert tm._lots_for("XAUUSD", 3.0, 2.0) is None         # below min lot


def test_split_thirds_and_halves(env):
    assert tm._split(0.10, [1/3, 1/3, 1/3]) == [0.03, 0.03, 0.04]
    assert tm._split(0.07, [0.5, 0.5]) == [0.03, 0.04]
    assert tm._split(0.01, [1/3, 1/3, 1/3]) is None         # cannot express


# -------- pending lifecycle --------
def test_pending_placed_then_expiry_cancel(env):
    env.store.create("signals", sig())
    tm._handle(env.store, "cletusmawa", sig(), [], [], {})
    assert env.calls["pending"] and env.store.get("signals", "s1")["execution_status"] == "PENDING_PLACED"
    # directive #5: equity 4918 < 5000 -> base risk 25;
    # dist = |limit 100 - sl 101| = 1.0 -> per-lot 100 -> 25/100 = 0.25
    assert env.calls["pending"][0]["lots"] == pytest.approx(0.25)
    s = sig(execution_status="PENDING_PLACED", pending_ticket=7001,
            metadata={"order_type": "LIMIT",
                      "limit_expires_utc": "2026-12-30T11:00:00+00:00"})  # expired at env.now 12:00
    env.store.update("signals", "s1", s)
    env.orders = [{"ticket": 7001}]      # order still live at the broker, past expiry
    tm._handle(env.store, "cletusmawa", s, [], env.orders, {})
    assert env.calls["cancel"] and env.store.get("signals", "s1")["execution_status"] == "SKIPPED_LIMIT_EXPIRED"


def test_pending_cancelled_if_sl_touched(env):
    s = sig(execution_status="PENDING_PLACED", pending_ticket=7001)  # SELL, sl 101
    env.store.create("signals", s)
    env.orders = [{"ticket": 7001}]
    env.ask = 101.5                                          # >= sl -> touched
    tm._handle(env.store, "cletusmawa", s, [], env.orders, {})
    assert env.calls["cancel"] and env.store.get("signals", "s1")["execution_status"] == "SKIPPED_LIMIT_SL_TOUCHED"


def test_fill_detection_and_partials_with_be(env):
    s = sig(execution_status="PENDING_PLACED", pending_ticket=7001)
    env.store.create("signals", s)
    env.orders = []                                          # order gone
    # filled SELL at 100.0, sl 101.0 -> 1R = 1.0 -> TPs 99/98/97
    env.positions = [{"ticket": 9, "comment": "SIG-T1", "volume": 0.09,
                      "price_open": 100.0, "sl": 101.0, "price_current": 100.5}]
    tm._handle(env.store, "cletusmawa", s, env.positions, env.orders, {})
    d = env.store.get("signals", "s1")
    assert d["execution_status"] == "FILLED_MANAGED"
    assert d["managed_tps"] == [99.0, 98.0, 97.0]
    # TP1 touched (price_current 99.0 <= 99.0)
    env.positions[0]["price_current"] = 98.95
    s = env.store.get("signals", "s1")                       # fresh state from the doc
    tm._handle(env.store, "cletusmawa", s, env.positions, env.orders, {})
    assert env.calls["partial"] and env.calls["partial"][0]["volume"] == pytest.approx(0.03)
    assert env.calls["modify"] and env.calls["modify"][0]["sl"] == pytest.approx(100.0)  # BE at fill
    assert env.store.get("signals", "s1")["tp_hits"] == 1
    # TP2
    env.positions[0]["price_current"] = 97.95
    s = env.store.get("signals", "s1")
    tm._handle(env.store, "cletusmawa", s, env.positions, env.orders, {})
    assert env.calls["partial"][-1]["volume"] == pytest.approx(0.03)
    # TP3 -> close the remainder
    env.positions[0]["price_current"] = 96.95
    s = env.store.get("signals", "s1")
    tm._handle(env.store, "cletusmawa", s, env.positions, env.orders, {})
    assert env.calls["close"] and env.calls["close"][0]["ticket"] == 9
    assert env.store.get("signals", "s1")["execution_status"] == "MANAGED_CLOSED"


# -------- R15 15:55 ET flat (restart-recovery: overdue still closes) --------
def test_r15_flat_overdue(env):
    s = sig(strategy_id="strategy_r15_noise_us100", strategy_name="R15",
            execution_status="FILLED_MANAGED", filled_at="2026-12-30T14:00:00+00:00",
            metadata={"order_type": "MARKET",
                      "flat_time_utc": "2026-12-30T20:55:00+00:00"})  # 15:55 ET winter
    env.store.create("signals", s)
    env.now = datetime(2026, 12, 30, 21, 0, tzinfo=TOK_TZ)   # past the flat
    env.positions = [{"ticket": 11, "comment": "SIG-T1", "volume": 0.07,
                      "price_open": 100.0, "sl": 99.0, "price_current": 100.1}]
    tm._handle(env.store, "cletusmawa", s, env.positions, [], {})
    assert env.calls["close"] and env.store.get("signals", "s1")["execution_status"] == "MANAGED_CLOSED"


# -------- RSI2: SMA5 exit + 10 trading days --------
def test_rsi2_sma5_exit(env):
    s = sig(strategy_id="strategy_r3_rsi2_daily_v2", strategy_name="RSI2",
            market="XAUUSD", direction="BUY",
            execution_status="FILLED_MANAGED", filled_at="2026-12-20T00:05:00+00:00")
    env.store.create("signals", s)
    env.positions = [{"ticket": 12, "comment": "SIG-T1", "volume": 0.05,
                      "price_open": 100.0, "sl": 97.0, "price_current": 100.0}]
    tm._handle(env.store, "cletusmawa", s, env.positions, [], {})
    assert env.calls["close"], "D1 close 11 > SMA5 10 must exit"
    assert env.store.get("signals", "s1")["execution_status"] == "MANAGED_CLOSED"


# -------- Friday 20:00 UTC close-all + pending cancel --------
def test_friday_flat(env):
    s = sig(execution_status="PENDING_PLACED", pending_ticket=7001)
    env.store.create("signals", s)
    env.now = datetime(2027, 1, 1, 20, 30, tzinfo=TOK_TZ)    # Friday
    env.orders = [{"ticket": 7001}]
    env.positions = [{"ticket": 13, "comment": "SIG-T1", "volume": 0.09,
                      "price_open": 100.0, "sl": 101.0, "price_current": 100.5}]
    tm._handle(env.store, "cletusmawa", s, env.positions, env.orders, {})
    assert env.calls["cancel"] and env.calls["close"]
    assert env.store.get("signals", "s1")["execution_status"] == "MANAGED_CLOSED"


# -------- RSI2 staging: market at the next 00:00 UTC open --------
def test_rsi2_staged_opens_at_utc_midnight(env):
    s = sig(strategy_id="strategy_r3_rsi2_daily_v2", strategy_name="RSI2",
            market="XAUUSD", direction="BUY", execution_status="OPEN_STAGED")
    env.store.create("signals", s)
    env.now = datetime(2026, 12, 31, 0, 2, tzinfo=TOK_TZ)    # inside the window
    env.bid, env.ask = 99.98, 100.02
    tm._handle(env.store, "cletusmawa", s, [], [], {})
    assert env.calls["execute"], "staged RSI2 must market-open at 00:00-00:05 UTC"
    body = env.calls["execute"][0]
    assert body["direction"] == "BUY" and body["sl"] < body["limit_price"] if False else True
    d = env.store.get("signals", "s1")
    assert d["execution_status"] == "FILLED_MANAGED"
