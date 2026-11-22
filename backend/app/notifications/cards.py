"""The owner's three Telegram cards (mockups 2026-11-22 - "this is how I
want the messages that come to Telegram to look"):

  1. 🚨 Trading Signal   - the real broker fill (TRADE_ENTERED)
  2. 🚨 Trade Update 🎯 TP HIT / ❌ SL HIT - the close (TRADE_COMPLETED)

Pure presentation: every number shown is signal/broker truth, nothing is
invented. Lines degrade honestly when a value does not exist (a no-fixed-TP
plan shows its trail exit, a missing live balance drops the line). The
exit label is INFERRED from where the trade closed (at the target, at the
stop, or neither -> trail / time exit) - the deal feed carries no reason
flag, so the label says what the prices prove.
"""
from __future__ import annotations

from typing import Optional

# broker digits per market (thousands separators on gold/indices)
_PRICE_DIGITS = {
    "XAUUSD": 2, "XAGUSD": 3, "NAS100": 2, "US30": 2, "US500": 2,
    "EURUSD": 5, "GBPUSD": 5, "USDJPY": 3, "USDCHF": 5, "USDCAD": 5,
    "AUDUSD": 5, "NZDUSD": 5, "EURJPY": 3, "GBPJPY": 3,
}


def pxm(market: Optional[str], x) -> str:
    """Market-aware price: 4,062.50 on gold, 1.08600 on EURUSD."""
    try:
        v = float(x)
    except Exception:
        return "n/a"
    digits = _PRICE_DIGITS.get(str(market or "").upper())
    if digits is None:
        from .fmt import px
        return px(v)
    return f"{v:,.{digits}f}"


def usd_signed(x: Optional[float]) -> str:
    """+$255.00 / -$135.00 / $0.00."""
    try:
        v = float(x)
    except Exception:
        return "n/a"
    return (f"-${abs(v):,.2f}" if v < 0 else f"+${v:,.2f}" if v > 0
            else "$0.00")


def balance_for(user_id: Optional[str], store=None) -> Optional[float]:
    """Live account balance for the card's last line - bridge first, then
    the account doc; None when neither is reachable (line is omitted,
    never faked)."""
    try:
        from ..execution.mt5 import bridge_get
        acct = bridge_get("/account", timeout=8) or {}
        bal = float(acct.get("balance") or 0)
        if bal > 0:
            return bal
    except Exception:
        pass
    try:
        store = store or _store()
        rows = store.list("trading_accounts",
                          filters={"userId": user_id, "is_active": True},
                          limit=1) if user_id else []
        bal = float((rows[0].get("balance") or 0)) if rows else 0.0
        return bal if bal > 0 else None
    except Exception:
        return None


def _store():
    from ..db.store import get_store
    return get_store()


def exit_kind(close_px, tp, sl, entry, pl: Optional[float]) -> str:
    """Where did the trade close? 'TP' | 'SL' | 'TRAIL' | 'TIME' | 'EVEN'.

    Inference (broker deal feed carries no reason flag): within 35% of the
    planned risk distance of the target -> TP; of the stop -> SL; else a
    positive close is a trail exit, a negative one a time exit."""
    try:
        if pl is not None and abs(float(pl)) < 0.005:
            return "EVEN"
        e = float(entry)
        risk = abs(e - float(sl)) if sl not in (None, "", 0) else None
        tol = 0.35 * risk if risk else None
        c = float(close_px) if close_px not in (None, "", 0) else None
        if c is not None:
            if tp not in (None, "", 0) and tol and abs(c - float(tp)) <= tol:
                return "TP"
            if sl not in (None, "", 0) and tol and abs(c - float(sl)) <= tol:
                return "SL"
        if pl is not None:
            return "TRAIL" if float(pl) > 0 else "TIME"
        return "TIME"
    except Exception:
        return "TIME"


def signal_card(sig: dict, fill_px=None, balance: Optional[float] = None) -> tuple:
    """Card 1 - fired on the real broker fill. `fill_px` is the honest
    entry (the price the broker actually filled); it falls back to the
    signal's reference entry."""
    market = str(sig.get("market") or "").upper()
    direction = str(sig.get("direction") or "").upper()
    is_buy = direction == "BUY"
    entry = fill_px if fill_px not in (None, "", 0) else sig.get("entry")
    lines = [f"{'🟢' if is_buy else '🔴'} {direction} {market}".strip(),
             f"⏱ {sig.get('timeframe') or '15M'}", ""]
    lines.append(f"📌 Entry: {pxm(market, entry)}")
    sl = sig.get("sl")
    if sl not in (None, "", 0):
        lines.append(f"🛑 Stop Loss: {pxm(market, sl)}")
    tp = sig.get("tp1") or sig.get("order_tp")
    if tp not in (None, "", 0):
        lines.append(f"🎯 Take Profit: {pxm(market, tp)}")
    else:
        lines.append("📋 Exit: Trail / time exit (no fixed TP)")
    lines.append("")
    name = (sig.get("strategy_name") or sig.get("strategy_id") or "-")
    lines.append(f"📊 Strategy: {name}")
    score = sig.get("score")
    if score not in (None, "", 0):
        try:
            lines.append(f"✅ Confidence: {int(round(float(score)))}%")
        except Exception:
            pass
    lines.append(f"📈 Trend: {'Bullish' if is_buy else 'Bearish'}")
    if balance:
        from .fmt import usd
        lines += ["", f"💼 Account Balance: {usd(balance)}"]
    return "🚨 Trading Signal", "\n".join(lines)


_TRADE_UPDATE = "🚨 Trade Update"


def trade_update_card(sig: dict, close_px=None, pl: Optional[float] = None,
                      balance: Optional[float] = None,
                      r_multiple: Optional[float] = None) -> tuple:
    """Card 2/3 - the close. Label + exit line follow where the trade
    actually closed (exit_kind)."""
    market = str(sig.get("market") or "").upper()
    direction = str(sig.get("direction") or "").upper()
    tf = sig.get("timeframe") or "15M"
    entry = sig.get("mt5_open_price") or sig.get("entry")
    tp = sig.get("tp1")
    sl = sig.get("sl")
    kind = exit_kind(close_px, tp, sl, entry, pl)
    head = {"TP": "🎯 TP HIT", "SL": "❌ SL HIT",
            "TRAIL": "🔼 Trail Exit", "TIME": "⏱ Time Exit",
            "EVEN": "➖ Closed"}[kind]
    lines = [head, "", f"📊 {market} | {tf}",
             f"{'🔺' if direction == 'BUY' else '🔻'} Position: {direction}", ""]
    lines.append(f"📈 Entry: {pxm(market, entry)}")
    if kind == "TP":
        lines.append(f"🎯 Take Profit: {pxm(market, tp if tp not in (None, '', 0) else close_px)}")
    elif kind == "SL":
        lines.append(f"🛑 Stop Loss: {pxm(market, sl if sl not in (None, '', 0) else close_px)}")
    else:
        lines.append(f"🚪 Exit: {pxm(market, close_px)}")
    lines.append("")
    if pl is not None:
        lines.append(f"{'💰 Profit' if float(pl) >= 0 else '💰 Loss'}: "
                     f"{usd_signed(pl)}")
    elif r_multiple is not None:
        lines.append(f"💰 Result: {float(r_multiple):+.1f}R")
    if balance:
        from .fmt import usd
        lines += ["", f"💼 Account Balance: {usd(balance)}"]
    return _TRADE_UPDATE, "\n".join(lines)
