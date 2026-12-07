"""Broker-facing side of the challenge engine.

The math lives in manager.py. This module reads the account, the bridge,
and the calendar, then asks the math for a verdict. A governed account
whose snapshot cannot be built is refused. An account with the engine
turned off is left to the existing guards.

Missing `risk_events` table (migration not applied yet) only drops the
audit row. The verdict, the lock, and the in-app notification still happen.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, Optional

from .manager import (
    day_mark, evaluate_entry, guard_action, normalize_rules, trading_day,
)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _active(user_id: str):
    """(account, registry_missing). A missing table is not a refusal.
    Any other read error propagates so the entry gate fails closed.
    """
    from ..api.routes_accounts import active_account
    from ..execution.mt5 import _registry_unprovisioned
    try:
        return active_account(user_id), False
    except Exception as exc:
        if _registry_unprovisioned(exc):
            return None, True
        raise


def rules_for_account(account: Optional[dict]) -> Dict[str, Any]:
    """Stored challenge_rules, or the defaults with the engine off.

    The engine stays off until the Risk screen saves enabled=true, so a
    deploy does not start refusing orders before the owner confirms the
    limits. Once enabled, a failed read refuses the order.
    """
    raw = (account or {}).get("challenge_rules")
    if not isinstance(raw, dict):
        raw = {}
    return normalize_rules(raw)


def _pip(market: str) -> float:
    from ..execution.mt5 import PIP_SIZE
    return float(PIP_SIZE.get(market) or 0.0001)


def _read_broker(market: Optional[str]) -> Dict[str, Any]:
    """Equity, positions, specs, spread. Raises if a required read fails."""
    from ..execution.mt5 import bridge_get
    acct = bridge_get("/account", timeout=6)
    if not isinstance(acct, dict) or acct.get("equity") is None or acct.get("balance") is None:
        raise RuntimeError("bridge account snapshot missing equity or balance")
    pos = bridge_get("/positions", timeout=6)
    if not isinstance(pos, dict) or not isinstance(pos.get("positions"), list):
        raise RuntimeError("bridge positions unreadable")
    spec = None
    spread = None
    if market:
        info = bridge_get(f"/symbol_info?market={market}", timeout=4)
        if not isinstance(info, dict):
            raise RuntimeError("symbol specs unreadable")
        spec = info
        quote = bridge_get(f"/quote?market={market}", timeout=4)
        if isinstance(quote, dict) and quote.get("ask") and quote.get("bid"):
            spread = (float(quote["ask"]) - float(quote["bid"])) / _pip(market)
        else:
            raise RuntimeError("spread unreadable")
    return {"account": acct, "positions": pos["positions"], "spec": spec, "spread_pips": spread}


def _news(market: str):
    """True/False, or None when the calendar cannot be read (the check skips)."""
    try:
        from ..market_data.calendar import is_blackout
        flag, ev = is_blackout(market)
        return bool(flag), (ev or {}).get("title")
    except Exception:
        return None, None


def _loss_streak(user_id: str, day: str) -> int:
    from ..db.store import get_store
    sigs = get_store().list("signals", filters={"userId": user_id, "status": "CLOSED_MT5"},
                            order_by="createdAt", desc=True, limit=20)
    streak = 0
    for sig in sigs:
        stamp = sig.get("day") or str(sig.get("createdAt") or "")[:10]
        if stamp != day:
            break
        pl = sig.get("mt5_pl")
        if pl is None:
            raise RuntimeError("closed trade has no P/L")
        if float(pl) < 0:
            streak += 1
        else:
            break
    return streak


def _profit_history(user_id: str) -> Dict[str, float]:
    """Closed-trade profit by day. Raises if the store read fails."""
    from ..db.store import get_store
    sigs = get_store().list("signals", filters={"userId": user_id, "status": "CLOSED_MT5"},
                            order_by="createdAt", desc=True, limit=400)
    by_day: Dict[str, float] = {}
    for sig in sigs:
        pl = sig.get("mt5_pl")
        if pl is None:
            continue
        day = sig.get("day") or str(sig.get("createdAt") or "")[:10]
        if not day:
            continue
        by_day[day] = by_day.get(day, 0.0) + float(pl)
    days = [d for d, v in by_day.items() if v != 0]
    return {
        "total_profit": sum(v for v in by_day.values() if v > 0),
        "best_day_profit": max(by_day.values()) if by_day else 0.0,
        "trading_days": len(days),
        "by_day": by_day,
    }


def _position_risks(positions: list) -> list:
    out = []
    for p in positions:
        risk = p.get("risk_usd")
        if risk is None:
            # Floating loss is the exposure we can see without a stop.
            risk = abs(float(p.get("profit") or 0.0))
        out.append({"symbol": p.get("symbol") or p.get("app_market") or "",
                    "risk_usd": float(risk or 0.0),
                    "ticket": p.get("ticket")})
    return out


def _persist_mark(account: dict, mark: dict, peak: float) -> None:
    if not account or not account.get("id"):
        return
    from ..db.store import get_store
    get_store().update("trading_accounts", account["id"], {
        "challenge_day_mark": mark,
        "challenge_peak_equity": peak,
    })


def snapshot(user_id: str, account: Optional[dict], market: Optional[str] = None,
             now: Optional[datetime] = None) -> Dict[str, Any]:
    """Live snapshot. Raises when a governed read fails."""
    rules = rules_for_account(account)
    now = now or _now()
    broker = _read_broker(market if rules.get("enabled") else None) if rules.get("enabled") else {
        "account": {}, "positions": [], "spec": None, "spread_pips": None}
    if not rules.get("enabled"):
        return {"rules": rules, "positions": [], "locked": False}
    equity = float(broker["account"]["equity"])
    balance = float(broker["account"]["balance"])
    marked = day_mark(account or {}, equity, balance, now, rules)
    if marked["fresh"] or abs(marked["peak"] - float((account or {}).get("challenge_peak_equity") or 0)) > 1e-6:
        try:
            _persist_mark(account or {}, marked["mark"], marked["peak"])
        except Exception:
            # The mark is still in this snapshot. A failed write does not
            # invent a looser number; the next read will try again.
            pass
    day = marked["day"]
    hist = _profit_history(user_id)
    news_flag, news_title = (None, None)
    if market and rules.get("news_blackout"):
        news_flag, news_title = _news(market)
    return {
        "rules": rules,
        "equity": equity,
        "balance": balance,
        "day_start_equity": marked["day_start_equity"],
        "day_start_balance": marked["day_start_balance"],
        "peak_equity": marked["peak"],
        "locked": marked["locked"],
        "day": day,
        "positions": _position_risks(broker["positions"]),
        "consecutive_losses": _loss_streak(user_id, day),
        "news_blackout": news_flag,
        "news_title": news_title,
        "spread_pips": broker.get("spread_pips"),
        "spec": broker.get("spec"),
        "total_profit": hist["total_profit"],
        "best_day_profit": hist["best_day_profit"],
        "today_profit": hist["by_day"].get(day, 0.0),
        "trading_days": hist["trading_days"],
    }


def _alert(user_id: str, code: str, reason: str) -> None:
    try:
        from ..notifications.service import notify
        notify(user_id, "RISK_GUARD", f"Risk guard: {code}", reason[:400],
               meta={"code": code})
    except Exception:
        pass
    try:
        from ..db.store import get_store
        get_store().create("risk_events", {
            "userId": user_id, "code": code, "reason": reason[:400],
            "createdAt": _now().isoformat(),
        })
    except Exception:
        pass


def apply_entry_cap(user_id: str, market: str, lots: float, sl_distance: float,
                    tp_distance: Optional[float] = None) -> Dict[str, Any]:
    """Shrink-or-refuse. Not governed -> allowed, lots unchanged.
    Any failure while governed refuses the order.
    """
    account, missing = _active(user_id)
    if missing:
        return {"governed": False, "allowed": True, "lots": lots, "code": "OFF"}
    rules = rules_for_account(account)
    if not rules.get("enabled"):
        return {"governed": False, "allowed": True, "lots": lots, "code": "OFF"}
    snap = snapshot(user_id, account, market=market)
    verdict = evaluate_entry(rules, snap, {
        "symbol": market,
        "lots": lots,
        "sl_distance": sl_distance,
        "tp_distance": tp_distance,
        "spec": snap.get("spec") or {},
        "spread_pips": snap.get("spread_pips"),
    })
    if verdict.get("governed") and not verdict.get("allowed"):
        _alert(user_id, verdict.get("code") or "BLOCKED", verdict.get("reason") or "")
    return verdict


def tick_user(user_id: str) -> Dict[str, Any]:
    """Live guard. Hard limit closes bridge positions and locks the day.
    An unreadable book blocks entries (the lock is not set, nothing is closed).
    """
    from ..db.store import get_store
    account, missing = _active(user_id)
    if missing:
        return {"governed": False}
    rules = rules_for_account(account)
    if not rules.get("enabled"):
        return {"governed": False}
    try:
        snap = snapshot(user_id, account)
    except Exception as exc:
        _alert(user_id, "UNREADABLE", f"challenge snapshot failed ({type(exc).__name__}) — new trades blocked")
        return {"governed": True, "level": "unreadable", "block_entries": True}
    action = guard_action(rules, snap)
    if action.get("level") == "warn":
        day = snap.get("day")
        if account and account.get("challenge_warn_day") != day and account.get("id"):
            try:
                get_store().update("trading_accounts", account["id"], {"challenge_warn_day": day})
            except Exception:
                pass
            _alert(user_id, "BUFFER_WARN", action.get("reason") or "warning band")
    if action.get("close_all"):
        _lock_and_flatten(user_id, account, snap, action.get("reason") or "limit reached")
    return action


def _lock_and_flatten(user_id: str, account: Optional[dict], snap: dict, reason: str) -> None:
    from ..db.store import get_store
    from ..execution.mt5 import close_position, exec_hard_off
    day = snap.get("day") or ""
    if account and account.get("id"):
        try:
            get_store().update("trading_accounts", account["id"], {"challenge_lock_day": day})
        except Exception:
            pass
    _alert(user_id, "HARD_LIMIT", reason)
    if exec_hard_off():
        return
    if snap.get("locked"):
        return
    for p in snap.get("positions") or []:
        ticket = p.get("ticket")
        if not ticket:
            continue
        try:
            close_position(user_id, int(ticket), reason=f"challenge limit: {reason}"[:120])
        except Exception:
            pass


def screen_state(user_id: str) -> Dict[str, Any]:
    """What the Risk screen renders. A dead bridge is reported, not invented."""
    from ..risk.killswitch import current_level
    try:
        account, _missing = _active(user_id)
    except Exception:
        account = None
    rules = rules_for_account(account)
    out: Dict[str, Any] = {
        "rules": rules,
        "account_id": (account or {}).get("id"),
        "kill": current_level(),
        "snapshot_ok": False,
    }
    if not rules.get("enabled"):
        out["level"] = "off"
        return out
    try:
        snap = snapshot(user_id, account)
    except Exception as exc:
        out["level"] = "unreadable"
        out["reason"] = f"{type(exc).__name__}: the bridge or the book could not be read"
        return out
    from .manager import gauges
    g = gauges(rules, snap)
    action = guard_action(rules, snap)
    out.update({
        "snapshot_ok": bool(g.get("ok")),
        "gauges": g,
        "level": action.get("level"),
        "reason": action.get("reason"),
        "exposure_usd": round(sum(float(p.get("risk_usd") or 0) for p in snap.get("positions") or []), 2),
        "positions": len(snap.get("positions") or []),
        "locked": bool(snap.get("locked")),
        "day": snap.get("day"),
    })
    return out


def save_rules(user_id: str, patch: Dict[str, Any]) -> Dict[str, Any]:
    from ..db.store import get_store
    account, missing = _active(user_id)
    if missing:
        raise RuntimeError("trading accounts table is not created yet")
    if not account or not account.get("id"):
        raise RuntimeError("no active trading account")
    current = rules_for_account(account)
    merged = normalize_rules({**current, **(patch or {})})
    # normalize_rules drops unknown keys; preset application already ran.
    if patch and patch.get("preset") in ("aqua", "goat"):
        from .manager import apply_preset
        merged = apply_preset(patch["preset"], merged)
        if "enabled" in patch:
            merged["enabled"] = bool(patch["enabled"])
    get_store().update("trading_accounts", account["id"], {"challenge_rules": merged})
    return merged


def set_kill(user_id: str, engaged: bool) -> Dict[str, Any]:
    """The on-screen kill switch. Engaged stops new entries (level 1).

    It will not lower a kill switch that is already above level 1, and it
    will not clear a level 1 that this screen did not set.
    """
    from ..risk.killswitch import current_level, set_level
    from ..db.store import get_store
    cur = current_level()
    if cur.get("degraded_read"):
        raise RuntimeError("kill switch unreadable")
    level = int(cur.get("level") or 0)
    if engaged:
        if level == 0:
            set_level(1, user_id, reason="risk screen")
        elif level == 1 and cur.get("reason") != "risk screen":
            set_level(1, user_id, reason="risk screen")
    else:
        if level > 1:
            raise RuntimeError("a higher kill switch is on")
        if level == 1 and cur.get("reason") not in (None, "", "risk screen"):
            raise RuntimeError("kill switch was set outside this screen")
        if level == 1:
            set_level(0, user_id, reason="risk screen")
    account, missing = _active(user_id)
    if account and account.get("id") and not missing:
        get_store().update("trading_accounts", account["id"], {"kill_switch": bool(engaged)})
    return current_level()
