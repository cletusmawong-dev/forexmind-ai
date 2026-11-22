"""The owner's Telegram cards (mockups 2026-11-22 - "this is how I want
the messages that come to Telegram to look"): the Trading Signal card on
the real fill, the Trade Update card (TP HIT / SL HIT / trail / time
exit) on the close. The layouts are pinned LINE BY LINE, including the
market-aware price formatting and the honest omissions (no invented
balance, no invented targets)."""
from __future__ import annotations

import pytest


# ---------------------------------------------------------------- helpers
def test_usd_signed():
    from app.notifications.cards import usd_signed
    assert usd_signed(255.0) == "+$255.00"
    assert usd_signed(-135.0) == "-$135.00"
    assert usd_signed(0) == "$0.00"
    assert usd_signed(None) == "n/a"


def test_pxm_is_market_aware():
    from app.notifications.cards import pxm
    assert pxm("XAUUSD", 4062.5) == "4,062.50"       # the mockup's exact digits
    assert pxm("XAUUSD", 4088) == "4,088.00"
    assert pxm("EURUSD", 1.086) == "1.08600"
    assert pxm("USDJPY", 157.603) == "157.603"
    assert pxm("NAS100", 21500.25) == "21,500.25"
    assert pxm("XAUUSD", None) == "n/a"
    assert pxm(None, 1.234567) == "1.234567"         # unknown market -> trader px


# ---------------------------------------------------------------- exit kind
def test_exit_kind_inference():
    from app.notifications.cards import exit_kind
    # gold long: entry 4062.50, sl 4049 -> risk 13.5; tol = 4.725
    assert exit_kind(4088.0, 4088.0, 4049.0, 4062.5, 255.0) == "TP"
    assert exit_kind(4049.2, 4088.0, 4049.0, 4062.5, -134.0) == "SL"
    # winner that closed away from the target -> the trail took it out
    assert exit_kind(4075.0, 4088.0, 4049.0, 4062.5, 125.0) == "TRAIL"
    # loser away from the stop -> a time/deadline exit
    assert exit_kind(4055.0, 4088.0, 4049.0, 4062.5, -75.0) == "TIME"
    assert exit_kind(4062.5, 4088.0, 4049.0, 4062.5, 0.0) == "EVEN"
    # no stop known -> only the sign speaks
    assert exit_kind(1.09, 1.10, None, 1.08, 5.0) == "TRAIL"
    assert exit_kind(None, 1.10, 1.07, 1.08, -5.0) == "TIME"


# ---------------------------------------------------------------- card 1
def test_signal_card_matches_the_mockup():
    from app.notifications.cards import signal_card
    sig = {"market": "XAUUSD", "direction": "BUY", "timeframe": "15M",
           "entry": 4062.5, "sl": 4049.0, "tp1": 4088.0,
           "strategy_name": "GOLDASIA", "score": 78}
    title, body = signal_card(sig, fill_px=4062.5, balance=4747.01)
    assert title == "🚨 Trading Signal"
    assert body == (
        "🟢 BUY XAUUSD\n"
        "⏱ 15M\n"
        "\n"
        "📌 Entry: 4,062.50\n"
        "🛑 Stop Loss: 4,049.00\n"
        "🎯 Take Profit: 4,088.00\n"
        "\n"
        "📊 Strategy: GOLDASIA\n"
        "✅ Confidence: 78%\n"
        "📈 Trend: Bullish\n"
        "\n"
        "💼 Account Balance: $4,747.01")


def test_signal_card_sell_and_no_tp_plan():
    from app.notifications.cards import signal_card
    sig = {"market": "USDJPY", "direction": "SELL", "timeframe": "15M",
           "entry": 157.603, "sl": 158.4, "tp1": None,
           "strategy_name": "UJ-LTC", "score": 0}   # no score -> no line
    title, body = signal_card(sig, fill_px=157.603, balance=None)
    assert title == "🚨 Trading Signal"
    assert "🔴 SELL USDJPY" in body and "⏱ 15M" in body
    assert "📌 Entry: 157.603" in body
    assert "🛑 Stop Loss: 158.400" in body
    assert "📋 Exit: Trail / time exit (no fixed TP)" in body
    assert "Take Profit" not in body                # never an invented target
    assert "Confidence" not in body                 # score 0 -> honest omission
    assert "📈 Trend: Bearish" in body
    assert "Account Balance" not in body            # nothing fake when unreachable


# ---------------------------------------------------------------- card 2/3
def test_tp_hit_card_matches_the_mockup():
    from app.notifications.cards import trade_update_card
    sig = {"market": "XAUUSD", "direction": "BUY", "timeframe": "15M",
           "entry": 4062.5, "sl": 4049.0, "tp1": 4088.0}
    title, body = trade_update_card(sig, close_px=4088.0, pl=255.0,
                                    balance=5002.01)
    assert title == "🚨 Trade Update"
    assert body == (
        "🎯 TP HIT\n"
        "\n"
        "📊 XAUUSD | 15M\n"
        "🔺 Position: BUY\n"
        "\n"
        "📈 Entry: 4,062.50\n"
        "🎯 Take Profit: 4,088.00\n"
        "\n"
        "💰 Profit: +$255.00\n"
        "\n"
        "💼 Account Balance: $5,002.01")


def test_sl_hit_card_matches_the_mockup():
    from app.notifications.cards import trade_update_card
    sig = {"market": "XAUUSD", "direction": "BUY", "timeframe": "15M",
           "entry": 4062.5, "sl": 4049.0, "tp1": 4088.0}
    title, body = trade_update_card(sig, close_px=4049.0, pl=-135.0,
                                    balance=4612.01)
    assert title == "🚨 Trade Update"
    assert body == (
        "❌ SL HIT\n"
        "\n"
        "📊 XAUUSD | 15M\n"
        "🔺 Position: BUY\n"
        "\n"
        "📈 Entry: 4,062.50\n"
        "🛑 Stop Loss: 4,049.00\n"
        "\n"
        "💰 Loss: -$135.00\n"
        "\n"
        "💼 Account Balance: $4,612.01")


def test_trail_time_and_even_cards():
    from app.notifications.cards import trade_update_card
    sig = {"market": "XAUUSD", "direction": "BUY", "timeframe": "15M",
           "entry": 4062.5, "sl": 4049.0, "tp1": 4088.0}
    _, body = trade_update_card(sig, close_px=4075.0, pl=125.0, balance=None)
    assert "🔼 Trail Exit" in body and "🚪 Exit: 4,075.00" in body
    assert "💰 Profit: +$125.00" in body
    _, body = trade_update_card(sig, close_px=4055.0, pl=-75.0, balance=None)
    assert "⏱ Time Exit" in body and "🚪 Exit: 4,055.00" in body
    assert "💰 Loss: -$75.00" in body
    _, body = trade_update_card(sig, close_px=4062.5, pl=0.0, balance=None)
    assert "➖ Closed" in body
    # R fallback when the lot math is unavailable (tracker path)
    _, body = trade_update_card(sig, close_px=4075.0, pl=None, r_multiple=1.2)
    assert "💰 Result: +1.2R" in body


# ---------------------------------------------------------------- balance
def test_balance_prefers_the_bridge_then_the_doc(tmp_path, monkeypatch):
    from app.notifications import cards as C
    from app.db.store import LocalStore
    from app.execution import mt5 as X
    monkeypatch.setattr(X, "bridge_get",
                        lambda p, timeout=8: {"balance": 5002.01})
    assert C.balance_for("u1") == 5002.01            # bridge truth first
    monkeypatch.setattr(X, "bridge_get",
                        lambda p, timeout=8: (_ for _ in ()).throw(
                            RuntimeError("bridge down")))
    store = LocalStore(path=str(tmp_path / "db.json"))
    store.create("trading_accounts", {"userId": "u1", "is_active": True,
                                      "balance": 4800.0}, doc_id="a1")
    assert C.balance_for("u1", store=store) == 4800.0   # doc fallback
    monkeypatch.setattr(C, "_store", lambda: store)
    assert C.balance_for("nobody", store=store) is None  # omitted, never faked


# ---------------------------------------------------------------- end to end
def test_apply_fill_sends_the_mockup_card(fresh_store, monkeypatch):
    """The full TRADE_ENTERED path emits the owner's card, gold numbers
    with the mockup's formatting."""
    sent = []
    monkeypatch.setattr("app.notifications.telegram.send_telegram",
                        lambda uid, text: sent.append(text) or True)
    from app.config import settings
    monkeypatch.setattr(settings, "telegram_bot_token", "fake-token")
    from app.notifications import cards as C
    monkeypatch.setattr(C, "balance_for", lambda uid, store=None: 4747.01)
    from app.execution.mt5 import _apply_fill
    doc = fresh_store.create("signals", {
        "userId": "u1", "strategy_id": "strategy_gold_asia_range_bo",
        "strategy_name": "GOLDASIA", "market": "XAUUSD", "timeframe": "15M",
        "direction": "BUY", "entry": 4062.5, "sl": 4049.0, "tp1": 4088.0,
        "score": 78})
    _apply_fill(fresh_store, {**doc}, {"ticket": 9, "price": 4062.5,
                                       "volume": 0.1}, 0.1)
    assert len(sent) == 1
    assert "🚨 Trading Signal" in sent[0]
    assert "🟢 BUY XAUUSD" in sent[0]
    assert "📌 Entry: 4,062.50" in sent[0]
    assert "💼 Account Balance: $4,747.01" in sent[0]


def test_apply_deals_sends_the_trade_update_card(fresh_store, monkeypatch):
    """The broker-confirmed close emits the TP HIT card with the real
    dollars and the live balance."""
    sent = []
    monkeypatch.setattr("app.notifications.telegram.send_telegram",
                        lambda uid, text: sent.append(text) or True)
    from app.config import settings
    monkeypatch.setattr(settings, "telegram_bot_token", "fake-token")
    from app.notifications import cards as C
    monkeypatch.setattr(C, "balance_for", lambda uid, store=None: 5002.01)
    from app.config import settings
    monkeypatch.setattr(settings, "owner_user_id", "u1")   # vps mode is owner-only
    monkeypatch.setattr(settings, "bridge_url", "http://fake-bridge:8700")
    from app.execution import mt5 as X
    fresh_store.create("agent_goals", {"userId": "u1",
                                       "execution_mode": "vps"})
    fresh_store.create("signals", {
        "userId": "u1", "signal_id": "SIG-TU1",
        "strategy_id": "strategy_gold_asia_range_bo",
        "strategy_name": "GOLDASIA", "market": "XAUUSD", "timeframe": "15M",
        "direction": "BUY", "entry": 4062.5, "sl": 4049.0, "tp1": 4088.0,
        "completed": False, "status": "OPEN_MT5"})

    def deals(path, timeout=20):
        return {"deals": [
            {"position_id": 7, "entry": 0, "magic": X.MAGIC,
             "comment": "SIG-TU1", "volume": 0.1, "price": 4062.5,
             "profit": 0, "commission": 0, "swap": 0},
            {"position_id": 7, "entry": 1, "magic": X.MAGIC, "comment": "",
             "volume": 0.1, "price": 4088.0, "profit": 255.0,
             "commission": 0, "swap": 0},
        ]}

    monkeypatch.setattr(X, "bridge_get", deals)
    prev_conf = set(X._CONFIRMED_POSITIONS)   # module-global hygiene
    X._CONFIRMED_POSITIONS.discard("7")
    try:
        assert X.sync_deals("u1") == 1
    finally:
        X._CONFIRMED_POSITIONS.clear()
        X._CONFIRMED_POSITIONS.update(prev_conf)
    assert len(sent) == 1
    assert "🚨 Trade Update" in sent[0]
    assert "🎯 TP HIT" in sent[0]
    assert "💰 Profit: +$255.00" in sent[0]
    assert "💼 Account Balance: $5,002.01" in sent[0]
