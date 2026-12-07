"""Prop-firm challenge rule engine.

Pure functions. Nothing here talks to the broker, the database, or the
clock except through the values the caller passes in. If a governed check
cannot be computed, the verdict is a refusal. A refusal never becomes an
order.

The older percentage engine in propfirm.py stays in place. This module is
an additional gate: it can only block or shrink, and it does not replace
the kill switch, signals-only mode, or signal-id dedupe.
"""
from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional
from zoneinfo import ZoneInfo

# Editable starting points for the owner's $5k challenge. Not a promise
# that a firm still publishes these numbers — the Risk screen overwrites them.
PRESETS: Dict[str, Dict[str, Any]] = {
    "aqua": {
        "label": "Aqua Funded",
        "start_balance": 5000.0,
        "daily_loss_usd": 250.0,
        "daily_basis": "equity",
        "max_dd_usd": 500.0,
        "max_dd_type": "static",
        "phase_targets": {"phase1": 400.0, "phase2": 250.0, "funded": None},
        "min_trading_days": 0,
        "consistency_pct": 40.0,
    },
    "goat": {
        "label": "Goat Funded Traders",
        "start_balance": 5000.0,
        "daily_loss_usd": 250.0,
        "daily_basis": "balance",
        "max_dd_usd": 500.0,
        "max_dd_type": "trailing",
        "phase_targets": {"phase1": 400.0, "phase2": 250.0, "funded": None},
        "min_trading_days": 3,
        "consistency_pct": 30.0,
    },
}

PHASES = ("phase1", "phase2", "funded")


def default_rules() -> Dict[str, Any]:
    """Owner's stated challenge: $5k, $250 daily, $500 max, ~1% risk."""
    return {
        "enabled": False,
        "preset": "custom",
        "start_balance": 5000.0,
        "daily_loss_usd": 250.0,
        "daily_basis": "equity",
        "reset_time": "00:00",
        "timezone": "UTC",
        "max_dd_usd": 500.0,
        "max_dd_type": "static",
        "phase": "phase1",
        "phase_targets": {"phase1": 400.0, "phase2": 250.0, "funded": None},
        "min_trading_days": 0,
        "consistency_enabled": False,
        "consistency_pct": 40.0,
        "risk_pct": 1.0,
        "safety_margin": 0.15,
        "warn_fraction": 0.80,
        "max_positions": 3,
        "max_usd_exposure": 250.0,
        "max_spread_pips": 3.0,
        "news_blackout": True,
        "loss_cooldown_n": 3,
    }


def apply_preset(name: str, base: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    rules = {**default_rules(), **(base or {})}
    preset = PRESETS.get(str(name or "").lower())
    if not preset:
        rules["preset"] = "custom"
        return rules
    rules["preset"] = str(name).lower()
    for key in ("start_balance", "daily_loss_usd", "daily_basis", "max_dd_usd",
                "max_dd_type", "min_trading_days", "consistency_pct"):
        rules[key] = preset[key]
    rules["phase_targets"] = dict(preset["phase_targets"])
    rules["max_usd_exposure"] = float(preset["daily_loss_usd"])
    return rules


def _num(v) -> Optional[float]:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(f):
        return None
    return f


def _pos(v) -> Optional[float]:
    f = _num(v)
    return f if f is not None and f > 0 else None


def trading_day(now: datetime, tz_name: str, reset_time: str) -> str:
    """The challenge day id (YYYY-MM-DD) after the firm's reset clock.

    A reset of 17:00 means 16:59 still belongs to the previous day.
    An unknown timezone or a bad clock fails closed by raising.
    """
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    try:
        zone = ZoneInfo(str(tz_name or "UTC"))
    except Exception as exc:
        raise ValueError(f"unknown timezone {tz_name}") from exc
    local = now.astimezone(zone)
    try:
        hh, mm = str(reset_time or "00:00").split(":")
        reset_min = int(hh) * 60 + int(mm)
        if not (0 <= int(hh) <= 23 and 0 <= int(mm) <= 59):
            raise ValueError
    except Exception as exc:
        raise ValueError(f"bad reset time {reset_time}") from exc
    minutes = local.hour * 60 + local.minute
    day = local.date()
    if minutes < reset_min:
        day = day - timedelta(days=1)
    return day.isoformat()


def normalize_rules(raw: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Merge a stored document onto the defaults. Invalid numbers are dropped
    so a corrupt field cannot silently widen a limit — the default stays."""
    rules = default_rules()
    src = raw or {}
    if not isinstance(src, dict):
        return rules
    if "enabled" in src:
        rules["enabled"] = bool(src.get("enabled"))
    preset = str(src.get("preset") or "custom").lower()
    if preset in PRESETS:
        rules = apply_preset(preset, rules)
        rules["enabled"] = bool(src.get("enabled")) if "enabled" in src else rules["enabled"]
    rules["preset"] = preset if preset in PRESETS or preset == "custom" else "custom"
    for key in ("start_balance", "daily_loss_usd", "max_dd_usd", "risk_pct",
                "safety_margin", "warn_fraction", "max_usd_exposure",
                "max_spread_pips", "consistency_pct"):
        val = _pos(src.get(key)) if key != "safety_margin" else _num(src.get(key))
        if key == "safety_margin" and val is not None and 0 <= val < 1:
            rules[key] = val
        elif key == "warn_fraction" and val is not None and 0 < val <= 1:
            rules[key] = val
        elif key == "risk_pct" and val is not None and val <= 5:
            rules[key] = val
        elif val is not None and key not in ("safety_margin", "warn_fraction", "risk_pct"):
            rules[key] = val
    if str(src.get("daily_basis") or "") in ("equity", "balance"):
        rules["daily_basis"] = src["daily_basis"]
    if str(src.get("max_dd_type") or "") in ("static", "trailing"):
        rules["max_dd_type"] = src["max_dd_type"]
    if str(src.get("phase") or "") in PHASES:
        rules["phase"] = src["phase"]
    if isinstance(src.get("reset_time"), str):
        rules["reset_time"] = src["reset_time"]
    if isinstance(src.get("timezone"), str) and src["timezone"]:
        rules["timezone"] = src["timezone"]
    if isinstance(src.get("deadline"), str) and src["deadline"]:
        rules["deadline"] = src["deadline"]
    for key in ("manage_breakeven_r", "manage_trail_r"):
        val = _pos(src.get(key))
        if val is not None:
            rules[key] = val
    for key in ("min_trading_days", "max_positions", "loss_cooldown_n"):
        try:
            n = int(src.get(key))
        except (TypeError, ValueError):
            continue
        if n >= 0:
            rules[key] = n
    if "consistency_enabled" in src:
        rules["consistency_enabled"] = bool(src.get("consistency_enabled"))
    if "news_blackout" in src:
        rules["news_blackout"] = bool(src.get("news_blackout"))
    targets = src.get("phase_targets")
    if isinstance(targets, dict):
        merged = dict(rules["phase_targets"])
        for phase in ("phase1", "phase2"):
            val = _pos(targets.get(phase))
            if val is not None:
                merged[phase] = val
        if "funded" in targets:
            merged["funded"] = _pos(targets.get("funded"))
        rules["phase_targets"] = merged
    return rules


def _refuse(code: str, reason: str, **extra) -> Dict[str, Any]:
    return {"allowed": False, "governed": True, "code": code, "reason": reason,
            "lots": 0.0, **extra}


def day_mark(account: Dict[str, Any], equity: float, balance: float,
             now: datetime, rules: Dict[str, Any]) -> Dict[str, Any]:
    """Open of the challenge day, the trailing peak, and today's lock.

    The first reading of a new day becomes that day's start. The caller
    persists `mark` and `peak` when `fresh` is true.
    """
    rules = normalize_rules(rules)
    day = trading_day(now, rules["timezone"], rules["reset_time"])
    stored = (account or {}).get("challenge_day_mark") or {}
    fresh = stored.get("day") != day or _num(stored.get("equity")) is None or _num(stored.get("balance")) is None
    if fresh:
        mark = {"day": day, "equity": float(equity), "balance": float(balance)}
    else:
        mark = {"day": day, "equity": float(stored["equity"]), "balance": float(stored["balance"])}
    peak = _num((account or {}).get("challenge_peak_equity"))
    peak = max(peak if peak is not None else float(equity), float(equity))
    return {
        "day": day,
        "fresh": fresh,
        "mark": mark,
        "peak": peak,
        "locked": (account or {}).get("challenge_lock_day") == day,
        "day_start_equity": mark["equity"],
        "day_start_balance": mark["balance"],
    }


def loss_used(rules: Dict[str, Any], snap: Dict[str, Any]) -> Dict[str, Any]:
    """Daily and max-drawdown loss already consumed, in USD.

    Raises ValueError when a governed account is missing the reference
    the rule is measured from. Callers turn that into a refusal.
    """
    equity = _num(snap.get("equity"))
    balance = _num(snap.get("balance"))
    if equity is None or balance is None:
        raise ValueError("equity and balance are required")
    basis = rules.get("daily_basis") or "equity"
    if basis == "balance":
        start = _num(snap.get("day_start_balance"))
        current = balance
    else:
        start = _num(snap.get("day_start_equity"))
        current = equity
    if start is None:
        raise ValueError(f"day-start {basis} is missing")
    daily_used = max(0.0, start - current)

    if rules.get("max_dd_type") == "trailing":
        peak = _num(snap.get("peak_equity"))
        if peak is None:
            raise ValueError("trailing drawdown needs a peak equity")
        max_used = max(0.0, peak - equity)
        max_base = peak
    else:
        anchor = _pos(rules.get("start_balance"))
        if anchor is None:
            raise ValueError("static drawdown needs a start balance")
        max_used = max(0.0, anchor - equity)
        max_base = anchor
    return {
        "daily_used": daily_used,
        "daily_limit": float(rules["daily_loss_usd"]),
        "daily_left": float(rules["daily_loss_usd"]) - daily_used,
        "max_used": max_used,
        "max_limit": float(rules["max_dd_usd"]),
        "max_left": float(rules["max_dd_usd"]) - max_used,
        "max_base": max_base,
        "equity": equity,
        "balance": balance,
    }


def gauges(rules: Dict[str, Any], snap: Dict[str, Any]) -> Dict[str, Any]:
    """Dashboard numbers. `ok` is False when the buffers cannot be computed."""
    try:
        used = loss_used(rules, snap)
    except ValueError as exc:
        return {"ok": False, "reason": str(exc)}
    phase = rules.get("phase") or "phase1"
    target = (rules.get("phase_targets") or {}).get(phase)
    start = _pos(rules.get("start_balance")) or used["balance"]
    profit = used["equity"] - start
    progress = None
    if target:
        progress = max(0.0, min(999.0, 100.0 * profit / float(target)))
    daily_frac = used["daily_used"] / used["daily_limit"] if used["daily_limit"] else 1.0
    max_frac = used["max_used"] / used["max_limit"] if used["max_limit"] else 1.0
    return {
        "ok": True,
        "daily_used": round(used["daily_used"], 2),
        "daily_left": round(used["daily_left"], 2),
        "daily_limit": used["daily_limit"],
        "daily_frac": round(daily_frac, 4),
        "max_used": round(used["max_used"], 2),
        "max_left": round(used["max_left"], 2),
        "max_limit": used["max_limit"],
        "max_frac": round(max_frac, 4),
        "profit": round(profit, 2),
        "target": target,
        "target_frac": None if progress is None else round(progress / 100.0, 4),
        "phase": phase,
        "warn": daily_frac >= float(rules["warn_fraction"]) or max_frac >= float(rules["warn_fraction"]),
        "hard": used["daily_left"] <= 0 or used["max_left"] <= 0,
        "trading_days": int(snap.get("trading_days") or 0),
        "min_trading_days": int(rules.get("min_trading_days") or 0),
    }


def size_lots(risk_usd: float, sl_distance: float, spec: Dict[str, Any]) -> Optional[float]:
    """Lots that risk at most `risk_usd` if the stop is hit.

    Uses the broker contract: loss per lot = (sl_distance / tick_size) * tick_value.
    Rounds DOWN to volume_step so the order cannot step over the cap.
    Returns None when the spec is incomplete — the caller must refuse.
    """
    risk = _pos(risk_usd)
    dist = _pos(sl_distance)
    tick = _pos((spec or {}).get("trade_tick_size"))
    value = _num((spec or {}).get("trade_tick_value"))
    if risk is None or dist is None or tick is None or value is None or value <= 0:
        return None
    step = _pos((spec or {}).get("volume_step")) or 0.01
    vmin = _pos((spec or {}).get("volume_min")) or step
    vmax = _pos((spec or {}).get("volume_max"))
    per_lot = (dist / tick) * value
    if per_lot <= 0:
        return None
    raw = risk / per_lot
    lots = math.floor((raw + 1e-12) / step) * step
    if vmax is not None:
        lots = min(lots, math.floor(vmax / step) * step)
    lots = round(lots, 8)
    if lots + 1e-12 < vmin:
        return 0.0
    return lots


def order_risk_usd(lots: float, sl_distance: float, spec: Dict[str, Any]) -> Optional[float]:
    tick = _pos((spec or {}).get("trade_tick_size"))
    value = _num((spec or {}).get("trade_tick_value"))
    dist = _pos(sl_distance)
    vol = _num(lots)
    if tick is None or value is None or value <= 0 or dist is None or vol is None or vol < 0:
        return None
    return (dist / tick) * value * vol


def _usd_roots(symbol: str) -> set:
    m = "".join(ch for ch in str(symbol or "").upper() if ch.isalpha())
    while m and m[-1] in "M":
        m = m[:-1]
    if len(m) >= 6:
        return {m[:3], m[3:6]}
    return {m} if m else set()


def evaluate_entry(rules: Dict[str, Any], snap: Dict[str, Any],
                   order: Dict[str, Any]) -> Dict[str, Any]:
    """Pre-trade verdict. `order` needs symbol, sl_distance, lots (proposed),
    and spec (tick value/size, volume step). spread_pips and news_blackout
    may be None. None news means the calendar could not be read and the
    news check is skipped. A missing spec or a missing buffer is a refusal.
    """
    rules = normalize_rules(rules)
    if not rules.get("enabled"):
        return {"allowed": True, "governed": False, "code": "OFF", "reason": "",
                "lots": _num(order.get("lots")) or 0.0}
    try:
        return _evaluate(rules, snap or {}, order or {})
    except Exception as exc:
        return _refuse("RISK_ENGINE",
                       f"risk engine failed ({type(exc).__name__}) — entry blocked")


def _evaluate(rules: Dict[str, Any], snap: Dict[str, Any],
              order: Dict[str, Any]) -> Dict[str, Any]:
    if snap.get("locked"):
        return _refuse("LOCKED", "challenge is locked for this trading day")
    try:
        used = loss_used(rules, snap)
    except ValueError as exc:
        return _refuse("UNREADABLE", f"{exc} — entry blocked")

    g = gauges(rules, snap)
    if used["daily_left"] <= 0:
        return _refuse("DAILY_LIMIT", "daily loss limit is reached", gauges=g)
    if used["max_left"] <= 0:
        return _refuse("MAX_DD", "maximum drawdown is reached", gauges=g)
    warn = float(rules["warn_fraction"])
    if g.get("daily_frac", 0) >= warn or g.get("max_frac", 0) >= warn:
        return _refuse("BUFFER_WARN",
                       "equity is inside the warning band — new trades are blocked",
                       gauges=g)

    positions = list(snap.get("positions") or [])
    if len(positions) >= int(rules["max_positions"]):
        return _refuse("MAX_POSITIONS",
                       f"{len(positions)} open positions (cap {rules['max_positions']})",
                       gauges=g)

    streak = int(snap.get("consecutive_losses") or 0)
    cap_n = int(rules["loss_cooldown_n"] or 0)
    if cap_n > 0 and streak >= cap_n:
        return _refuse("LOSS_COOLDOWN",
                       f"{streak} consecutive losses (cooldown {cap_n})", gauges=g)

    if rules.get("news_blackout") and snap.get("news_blackout") is True:
        title = snap.get("news_title") or "high-impact event"
        return _refuse("NEWS", f"news blackout ({title})", gauges=g)

    spread = _num(order.get("spread_pips"))
    if spread is None and order.get("spread_pips") is not None:
        return _refuse("SPREAD", "spread could not be read — entry blocked", gauges=g)
    if spread is not None and spread > float(rules["max_spread_pips"]):
        return _refuse("SPREAD",
                       f"spread {spread:.1f} pips is above {rules['max_spread_pips']}",
                       gauges=g)

    symbol = str(order.get("symbol") or "")
    roots = _usd_roots(symbol)
    open_usd = 0.0
    if "USD" in roots or not roots:
        for p in positions:
            proots = _usd_roots(p.get("symbol") or "")
            if "USD" in proots or proots & roots:
                val = _num(p.get("risk_usd"))
                if val is None:
                    return _refuse("EXPOSURE",
                                   "open risk could not be priced — entry blocked",
                                   gauges=g)
                open_usd += max(0.0, val)

    margin = float(rules["safety_margin"])
    room = min(used["daily_left"], used["max_left"]) * (1.0 - margin) - open_usd
    balance = used["balance"]
    risk_pct_cap = balance * float(rules["risk_pct"]) / 100.0
    room = min(room, risk_pct_cap)
    if room <= 0:
        return _refuse("NO_ROOM",
                       "remaining daily buffer, after the safety margin and open risk, is zero",
                       gauges=g)

    spec = order.get("spec") or {}
    dist = _pos(order.get("sl_distance"))
    if dist is None:
        return _refuse("SL", "stop distance is missing — entry blocked", gauges=g)
    sized = size_lots(room, dist, spec)
    if sized is None:
        return _refuse("SPECS",
                       "symbol specs (tick value, tick size, volume step) are unavailable — entry blocked",
                       gauges=g)
    if sized <= 0:
        return _refuse("SIZE",
                       "the stop is too wide for the remaining buffer at the broker's minimum volume",
                       gauges=g)
    proposed = _num(order.get("lots"))
    lots = sized if proposed is None else min(sized, proposed)
    if lots <= 0:
        return _refuse("SIZE", "proposed size is zero", gauges=g)
    risk = order_risk_usd(lots, dist, spec)
    if risk is None:
        return _refuse("SPECS", "could not price this order — entry blocked", gauges=g)
    if risk > room + 0.01:
        return _refuse("OVER_CAP",
                       f"order risks ${risk:.2f} but the capped room is ${room:.2f}",
                       gauges=g)
    if open_usd + risk > float(rules["max_usd_exposure"]) + 0.01:
        return _refuse("EXPOSURE",
                       f"USD exposure ${open_usd + risk:.2f} exceeds "
                       f"${float(rules['max_usd_exposure']):.2f}",
                       gauges=g)

    if rules.get("consistency_enabled"):
        why = _consistency_block(rules, snap, order, spec, dist, lots)
        if why:
            return _refuse("CONSISTENCY", why, gauges=g)

    return {
        "allowed": True, "governed": True, "code": "OK", "reason": "",
        "lots": round(lots, 8), "risk_usd": round(risk, 2),
        "room_usd": round(room, 2), "gauges": g,
    }


def _consistency_block(rules, snap, order, spec, dist, lots) -> Optional[str]:
    """Best day must stay within consistency_pct of total closed profit.

    Missing history fails closed while the rule is on. A trade with no
    take-profit is judged only against the history already booked.
    """
    total = _num(snap.get("total_profit"))
    best = _num(snap.get("best_day_profit"))
    today = _num(snap.get("today_profit"))
    if total is None or best is None or today is None:
        return "consistency rule is on but day-profit history is missing — entry blocked"
    pct = float(rules["consistency_pct"]) / 100.0
    if pct <= 0 or pct > 1:
        return "consistency percent is not usable — entry blocked"
    planned = 0.0
    tp = _pos(order.get("tp_distance"))
    if tp is not None:
        planned_risk = order_risk_usd(lots, dist, spec)
        if planned_risk is None:
            return "consistency rule could not price the target — entry blocked"
        planned = planned_risk * (tp / dist)
    new_best = max(best, today + planned)
    new_total = total + planned
    if new_total > 0 and new_best > pct * new_total + 0.01:
        return (f"this trade would put the best day at ${new_best:.0f}, "
                f"above {rules['consistency_pct']:g}% of ${new_total:.0f} profit")
    return None


def guard_action(rules: Dict[str, Any], snap: Dict[str, Any]) -> Dict[str, Any]:
    """What the live loop should do. Hard breach closes and locks.
    An unreadable snapshot blocks new trades and does not close anything,
    because a missing equity figure is not evidence of a breach.
    """
    rules = normalize_rules(rules)
    if not rules.get("enabled"):
        return {"governed": False, "level": "off", "block_entries": False,
                "close_all": False, "lock": False, "reason": ""}
    if snap.get("locked"):
        return {"governed": True, "level": "locked", "block_entries": True,
                "close_all": False, "lock": True, "reason": "locked for the day"}
    try:
        g = gauges(rules, snap)
    except Exception as exc:
        return {"governed": True, "level": "unreadable", "block_entries": True,
                "close_all": False, "lock": False,
                "reason": f"risk snapshot failed ({type(exc).__name__})"}
    if not g.get("ok"):
        return {"governed": True, "level": "unreadable", "block_entries": True,
                "close_all": False, "lock": False,
                "reason": g.get("reason") or "buffers could not be computed"}
    if g.get("hard"):
        which = "daily loss" if g["daily_left"] <= 0 else "maximum drawdown"
        return {"governed": True, "level": "hard", "block_entries": True,
                "close_all": True, "lock": True,
                "reason": f"{which} limit reached", "gauges": g}
    if g.get("warn"):
        return {"governed": True, "level": "warn", "block_entries": True,
                "close_all": False, "lock": False,
                "reason": "inside the warning band — new trades blocked", "gauges": g}
    return {"governed": True, "level": "ok", "block_entries": False,
            "close_all": False, "lock": False, "reason": "", "gauges": g}
