"""NEW BOOK v2 trade manager (IMPLEMENTATION_GUIDE-2.md section 4, owner
directive 2026-12-30 #1 - top priority).

A persistent, restart-safe manager for the six v2 modules. ALL state lives on
the signal docs (Supabase) - a restart re-derives everything from the broker
+ the docs, nothing is held only in memory.

Per-module plan:
  R16 gold CHoCH 30M  LIMIT @ metadata.limit_price, cancel at
                      metadata.limit_expires_utc (3h) or if SL touched pre-fill.
                      Partials 1/3 at +1R (then BE), 1/3 at +2R, rest at +3R.
                      Close after 48h.               [guide section 4]
  R3 TSMOM H1 v2      LIMIT 0.75 ATR pullback, 6h expiry. 50% at +1R (then BE),
                      rest at +3R (measured from the ACTUAL fill). Close 96h.
  R15 US100/BTC       MARKET at the checkpoint. NO TP. Flat 15:55 ET
                      (metadata.flat_time_utc, DST-aware; recovered after a
                      restart because the check re-runs every tick).
  R3 RSI2 daily v2    MARKET BUY at the next daily open (00:00 UTC, staged).
                      NO TP. Exit at the UTC daily close when D1 close > SMA5,
                      or after 10 trading days (entry day = 1). Holds weekends.
  Dark Venus v2       MARKET, broker TP 2.5R attached at entry. Close after 16h.

Common: Friday 20:00 UTC close + cancel pendings (no new entries: DV from
18:00, limit strategies from 20:00 - enforced in the entry gates); equity
sizing via equity_sizing_v2; $25 base risk until equity >= $5,000 (owner
directive #5, reduced stays $7.50); every action notifies + is persisted.

Signals are staged here only when the strategy doc's execution == "managed"
(record_only keeps the whole book research-only, owner directive).
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from ..config import settings
from ..db.store import get_store
from ..notifications.service import notify
from ..risk.strategy_rules import (DARK_VENUS_V2_GROUP, NEW_BOOK_IDS,
                                   R3_V2_GROUP, R16_R15_BASE_RISK)
from .mt5 import bridge_get, bridge_post, exec_hard_off, user_mode

log = logging.getLogger("fxm.trade_manager")

LIMIT_IDS = {"strategy_r16_gold_choch_30m", "strategy_r3_tsmom_h1_limit_v2"}
MAX_HOLD_H = {"strategy_r16_gold_choch_30m": 48, "strategy_r3_tsmom_h1_limit_v2": 96,
              "strategy_dark_venus_fixed_h1_v2": 16}
FLAT_IDS = {"strategy_r15_noise_us100", "strategy_r15_noise_btcusd"}


# ---------------------------------------------------------------- helpers
def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_utc(v: Any) -> Optional[datetime]:
    try:
        d = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except Exception:
        return None


def _equity() -> float:
    try:
        return float((bridge_get("/account", timeout=8) or {}).get("equity") or 0.0)
    except Exception:
        return 0.0


def effective_risk(base_risk: float, reduced: Optional[float], equity: float) -> float:
    """OWNER DIRECTIVE 2026-12-30 (#5): base risk $25 while the Aqua balance
    is below $5,000 (only ~$418 above the $4,500 floor); reduced size stays
    $7.50. Returns to the guide's $30 automatically once equity >= $5,000."""
    if reduced is not None and float(reduced) < float(base_risk):
        return float(reduced)
    if 0.0 < equity < 5000.0:
        return 25.0
    return float(base_risk)


def _lots_for(market: str, dist: float, risk_usd: float) -> Optional[float]:
    """Floor-to-step lots so dollar risk <= risk_usd at distance dist."""
    try:
        i = bridge_get(f"/symbol_info?market={market}", timeout=8) or {}
        tv, ts = float(i["trade_tick_value"]), float(i["trade_tick_size"])
        step, vmin = float(i["volume_step"] or 0.01), float(i["volume_min"] or 0.01)
        if dist <= 0 or tv <= 0 or ts <= 0:
            return None
        per_lot = dist / ts * tv
        lots = risk_usd / per_lot
        lots = float(int(lots / step) * step)
        return lots if lots >= vmin - 1e-9 else None
    except Exception:
        return None


def _split(volume: float, parts: List[float], step: float = 0.01) -> Optional[List[float]]:
    """Split a position volume into partial-close sizes (step-rounded, each
    >= step, sum <= volume). Returns None when the broker step can't express
    the plan (guide: skip rather than mis-manage)."""
    out, used = [], 0.0
    for i, f in enumerate(parts):
        if i == len(parts) - 1:                 # last leg takes the remainder
            v = float(int(((volume - used) + 1e-9) / step) * step)
        else:
            v = float(int((volume * f + 1e-9) / step) * step)
        if v < step - 1e-9:
            return None
        out.append(round(v, 2)); used += v
    return out if used <= volume + 1e-9 else None


def _notify(uid: str, kind: str, title: str, body: str, signal_id: str) -> None:
    try:
        notify(uid, kind, title, body, signal_id=signal_id)
    except Exception:
        pass


def _find_position(positions: List[dict], signal_id: str) -> Optional[dict]:
    for p in positions:
        if str(p.get("comment") or "") == str(signal_id):
            return p
    return None


# ---------------------------------------------------------------- main tick
def managed_tick() -> None:
    """Scheduler entry (every ~30s). Silent no-op when execution is off or
    no managed book exists."""
    try:
        if exec_hard_off() or settings.execution_mode != "mt5_bridge":
            return
        uid = settings.owner_user_id
        if user_mode(uid) != "vps":
            return
        store = get_store()
        sigs = store.list("signals", filters={"userId": uid, "completed": False},
                          limit=300) or []
        managed = [s for s in sigs
                   if s.get("strategy_id") in NEW_BOOK_IDS
                   and s.get("execution_status") in (
                       "PENDING_STAGED", "PENDING_PLACED", "FILLED_MANAGED",
                       "OPEN_STAGED", "MANAGED_CLOSED")]
        if not managed:
            return
        positions = list((bridge_get("/positions", timeout=8) or {}).get("positions") or [])
        orders = list((bridge_get("/orders", timeout=8) or {}).get("orders") or [])
        quotes: Dict[str, dict] = {}
        for sig in managed:
            try:
                _handle(store, uid, sig, positions, orders, quotes)
            except Exception as exc:      # one damaged row never starves the rest
                log.warning("managed tick %s failed: %s", sig.get("signal_id"), exc)
    except Exception:
        pass


def _handle(store, uid, sig, positions, orders, quotes) -> None:
    sid = str(sig.get("strategy_id") or "")
    st = sig.get("execution_status")
    sig_id = str(sig.get("signal_id") or sig.get("id"))

    # 1) Friday 20:00 UTC close-all (guide section 4) - idempotent via market state
    now = _now()
    if now.weekday() == 4 and now.hour >= 20:
        _friday_flat(store, uid, sig, positions, orders)
        return

    if st == "PENDING_STAGED":
        _place_pending(store, uid, sig)
        return

    if st == "PENDING_PLACED":
        _maintain_pending(store, uid, sig, positions, orders, quotes)
        return

    if st == "OPEN_STAGED":
        _open_staged_market(store, uid, sig)
        return

    if st == "FILLED_MANAGED":
        _manage_open(store, uid, sig, positions, quotes)


# ---------------------------------------------------------------- pendings
def _place_pending(store, uid, sig) -> None:
    sid = str(sig.get("strategy_id"))
    sig_id = str(sig.get("signal_id") or sig.get("id"))
    md = sig.get("metadata") or {}
    lp = float(md.get("limit_price") or 0)
    exp = _parse_utc(md.get("limit_expires_utc"))
    market = str(sig.get("market"))
    if lp <= 0 or exp is None or exp <= _now():
        store.update("signals", sig["id"], {"execution_status": "SKIPPED_LIMIT_BAD_META"})
        _notify(uid, "EXECUTION_SKIPPED", "Limit signal not placeable",
                f"{sig.get('strategy_name')}: missing/expired limit metadata - dropped.",
                sig_id)
        return
    eq = _equity()
    risk = effective_risk(float(sig.get("risk_usd_at_signal") or 30.0),
                          7.5 if sig.get("size_multiplier") and
                          float(sig["size_multiplier"]) < 1.0 else None, eq)
    dist = abs(lp - float(sig.get("sl") or 0))
    lots = _lots_for(market, dist, risk)
    if not lots:
        store.update("signals", sig["id"], {"execution_status": "SKIPPED_MIN_LOT"})
        _notify(uid, "EXECUTION_SKIPPED", "Order below broker minimum",
                f"{sig.get('strategy_name')} {market}: $ {risk:,.2f} risk at SL "
                f"distance {dist:,.5g} needs less than the minimum lot - skipped "
                "(guide: skip, never mis-size).", sig_id)
        return
    res = bridge_post("/pending", {
        "signal_id": sig_id, "symbol": market, "direction": sig.get("direction"),
        "lots": lots, "limit_price": lp, "sl": float(sig.get("sl") or 0),
        "tp": 0.0,                                    # manager does partials from the fill
        "magic": int((store.list("trading_accounts",
                                 filters={"userId": uid, "is_active": True},
                                 limit=1) or [{}])[0].get("magic") or 20260914),
    }, timeout=15)
    if not (res or {}).get("ok"):
        # stay STAGED - the next tick retries (transient broker state)
        _log_skip(store, sig, f"pending placement failed: {res}")
        return
    store.update("signals", sig["id"], {
        "execution_status": "PENDING_PLACED", "pending_ticket": res.get("ticket"),
        "pending_placed_at": _now().isoformat(), "pending_lots": res.get("volume"),
        "risk_usd_at_signal": round(risk, 2)})
    _notify(uid, "ENTRY", "Limit order placed",
            f"{sig.get('strategy_name')} {market} {sig.get('direction')} "
            f"{res.get('volume')} @ {res.get('price'):,.5g} - cancels "
            f"{exp.strftime('%H:%M UTC')} or on SL touch. Partials + BE are "
            "managed.", sig_id)


def _maintain_pending(store, uid, sig, positions, orders, quotes) -> None:
    sid = str(sig.get("strategy_id"))
    md = sig.get("metadata") or {}
    now = _now()
    sig_id = str(sig.get("signal_id") or sig.get("id"))
    exp = _parse_utc(md.get("limit_expires_utc"))
    ticket = sig.get("pending_ticket")
    live = any(str(o.get("ticket")) == str(ticket) for o in orders)
    pos = _find_position(positions, sig_id)

    if pos is not None:                              # FILLED
        _mark_filled(store, uid, sig, pos)
        return
    if not live:                                     # vanished without a fill
        store.update("signals", sig["id"], {"execution_status": "SKIPPED_LIMIT_GONE"})
        _notify(uid, "EXECUTION_SKIPPED", "Pending order gone",
                f"{sig.get('strategy_name')}: pending {ticket} disappeared without "
                "a fill (cancelled at the terminal?) - dropped.", sig_id)
        return
    if exp and now >= exp:
        _cancel(store, sig, ticket, "SKIPPED_LIMIT_EXPIRED",
                f"limit expired after {md.get('limit_expires_utc')} (guide section 4)")
        return
    # cancel-if-SL-touched-before-fill (guide section 4)
    market = str(sig.get("market"))
    q = quotes.get(market) or bridge_get(f"/quote?market={market}", timeout=8) or {}
    quotes[market] = q
    bid, ask = float(q.get("bid") or 0), float(q.get("ask") or 0)
    sl = float(sig.get("sl") or 0)
    if sl > 0 and bid > 0 and ask > 0:
        touched = (bid <= sl) if sig.get("direction") == "BUY" else (ask >= sl)
        if touched:
            _cancel(store, sig, ticket, "SKIPPED_LIMIT_SL_TOUCHED",
                    "SL was touched before the limit filled (guide section 4)")
            return


def _cancel(store, sig, ticket, status, why) -> None:
    try:
        bridge_post("/cancel_order", {"ticket": ticket}, timeout=15)
    except Exception:
        pass
    uid = settings.owner_user_id
    store.update("signals", sig["id"], {"execution_status": status,
                                        "managed_note": why})
    _notify(uid, "EXECUTION_SKIPPED", "Limit order cancelled",
            f"{sig.get('strategy_name')} {sig.get('market')}: pending {ticket} "
            f"cancelled - {why}.", str(sig.get("signal_id") or sig.get("id")))


def _log_skip(store, sig, note) -> None:
    try:
        store.update("signals", sig["id"], {"managed_note": str(note)[:200]})
    except Exception:
        pass


# ---------------------------------------------------------------- fills
def _mark_filled(store, uid, sig, pos) -> None:
    fill = float(pos.get("price_open") or 0)
    sl = float(pos.get("sl") or 0)
    r = abs(fill - sl)
    direction = sig.get("direction")
    sign = 1.0 if direction == "BUY" else -1.0
    sid = str(sig.get("strategy_id"))
    if sid == "strategy_r16_gold_choch_30m":
        tps = [round(fill + sign * r, 5), round(fill + sign * 2 * r, 5),
               round(fill + sign * 3 * r, 5)]
    else:                                            # R3 TSMOM: 50% at 1R, rest 3R
        tps = [round(fill + sign * r, 5), round(fill + sign * 3 * r, 5)]
    store.update("signals", sig["id"], {
        "execution_status": "FILLED_MANAGED", "mt5_ticket": pos.get("ticket"),
        "mt5_open_price": fill, "mt5_volume": pos.get("volume"),
        "filled_at": _now().isoformat(), "managed_tps": tps, "tp_hits": 0})
    _notify(uid, "ENTRY", "Limit filled - managing trade",
            f"{sig.get('strategy_name')} {sig.get('market')} filled {pos.get('volume')} "
            f"@ {fill:,.5g}; TP plan {tps} (from the ACTUAL fill, guide section 4).",
            str(sig.get("signal_id") or sig.get("id")))


# ---------------------------------------------------------------- staged opens
def _open_staged_market(store, uid, sig) -> None:
    """RSI2: MARKET BUY at the next daily open (00:00 UTC, guide section 4)."""
    now = _now()
    if not (now.hour == 0 and now.minute < 5):
        return
    eq = _equity()
    risk = effective_risk(float(sig.get("risk_usd_at_signal") or 30.0),
                          7.5 if sig.get("size_multiplier")
                          and float(sig["size_multiplier"]) < 1.0 else None, eq)
    market = str(sig.get("market"))
    q = bridge_get(f"/quote?market={market}", timeout=8) or {}
    ask = float(q.get("ask") or 0)
    if ask <= 0:
        return
    # SL = fill - 3 x daily ATR14 (guide): ATR from the bridge D1 bars
    atr = 0.0
    try:
        d = bridge_get(f"/rates?market={market}&tf=D1&count=20", timeout=10) or {}
        bars = (d.get("bars") or [])[-15:]
        trs = []
        for a, b in zip(bars[:-1], bars[1:]):
            tr = max(b["h"] - b["l"], abs(b["h"] - a["c"]), abs(b["l"] - a["c"]))
            trs.append(tr)
        atr = sum(trs) / len(trs) if trs else 0.0
    except Exception:
        pass
    if atr <= 0:
        _log_skip(store, sig, "no D1 ATR for RSI2 stop - retry next tick")
        return
    dist = 3.0 * atr
    lots = _lots_for(market, dist, risk)
    if not lots:
        store.update("signals", sig["id"], {"execution_status": "SKIPPED_MIN_LOT"})
        _notify(uid, "EXECUTION_SKIPPED", "Order below broker minimum",
                f"{sig.get('strategy_name')} {market}: min lot exceeds $ {risk:,.2f} "
                "risk - skipped.", str(sig.get("signal_id") or sig.get("id")))
        return
    res = bridge_post("/execute", {
        "signal_id": str(sig.get("signal_id") or sig.get("id")), "symbol": market,
        "direction": "BUY", "lots": lots, "sl": round(ask - dist, 5),
        "tp": 0.0}, timeout=20)
    if (res or {}).get("ok"):
        store.update("signals", sig["id"], {
            "execution_status": "FILLED_MANAGED", "mt5_ticket": res.get("ticket"),
            "mt5_open_price": res.get("price"), "mt5_volume": res.get("volume"),
            "filled_at": _now().isoformat(), "managed_tps": [],
            "risk_usd_at_signal": round(risk, 2)})
        _notify(uid, "ENTRY", "RSI2 daily entry filled",
                f"{sig.get('strategy_name')} {market} BUY {res.get('volume')} @ "
                f"{res.get('price'):,.5g}; SL 3xATR; exit on D1 close > SMA5 or "
                "after 10 trading days.", str(sig.get("signal_id") or sig.get("id")))
    else:
        _log_skip(store, sig, f"RSI2 open failed: {res}")


# ---------------------------------------------------------------- open positions
def _manage_open(store, uid, sig, positions, quotes) -> None:
    sid = str(sig.get("strategy_id"))
    sig_id = str(sig.get("signal_id") or sig.get("id"))
    pos = _find_position(positions, sig_id)
    now = _now()

    if pos is None:                                  # closed (TP/SL/manual)
        store.update("signals", sig["id"], {"execution_status": "MANAGED_CLOSED",
                                            "managed_note": "position no longer open"})
        return
    fill = sig.get("mt5_open_price") or pos.get("price_open")
    volume = float(pos.get("volume") or 0)
    pc = float(pos.get("price_current") or 0)
    direction = sig.get("direction")
    sign = 1.0 if direction == "BUY" else -1.0

    # R15: flat at 15:55 America/New_York (restart-safe: re-evaluated every tick)
    if sid in FLAT_IDS:
        flat = _parse_utc((sig.get("metadata") or {}).get("flat_time_utc"))
        if flat is None:                             # fallback: today's 15:55 ET
            from zoneinfo import ZoneInfo
            et = now.astimezone(ZoneInfo("America/New_York"))
            flat = et.replace(hour=15, minute=55, second=0, microsecond=0)
        if now >= flat:
            _close(store, uid, sig, pos, "R15 15:55 New York flat (guide section 4)")
            return

    # time exits
    mh = MAX_HOLD_H.get(sid)
    filled_at = _parse_utc(sig.get("filled_at"))
    if mh and filled_at and now - filled_at >= timedelta(hours=mh):
        _close(store, uid, sig, pos, f"{mh}h max hold reached (guide section 4)")
        return

    # RSI2: exit at the UTC daily close when close > SMA5, or after 10 trading days
    if sid == "strategy_r3_rsi2_daily_v2":
        try:
            d = bridge_get(f"/rates?market={sig.get('market')}&tf=D1&count=8",
                           timeout=10) or {}
            closes = [float(b["c"]) for b in (d.get("bars") or [])][-6:]
            if len(closes) == 6 and closes[-1] > sum(closes[:-1]) / 5.0:
                _close(store, uid, sig, pos,
                       "RSI2 exit: D1 close above SMA5 (guide section 4)")
                return
        except Exception:
            pass
        if filled_at:
            days = 0
            cur = filled_at.date()
            while cur <= now.date():
                if cur.weekday() < 5:
                    days += 1
                cur += timedelta(days=1)
            if days >= 10:                           # entry day counts as 1
                _close(store, uid, sig, pos,
                       "RSI2 exit: 10 trading days elapsed (guide section 4)")
                return

    # partials + breakeven (limit strategies only - DV uses the broker TP)
    tps = sig.get("managed_tps") or []
    hits = int(sig.get("tp_hits") or 0)
    if not tps or hits >= len(tps):
        return
    if pc <= 0:
        return
    tp = float(tps[hits])
    touched = (pc >= tp) if direction == "BUY" else (pc <= tp)
    if not touched:
        return
    if sid == "strategy_r16_gold_choch_30m":
        parts = _split(volume, [1/3, 1/3, 1/3])
        this_time = parts[0] if parts else None
        final = hits == 2                            # third hit closes the rest
    else:                                            # R3 TSMOM: 50% then rest
        parts = _split(volume, [0.5, 0.5])
        this_time = parts[0] if parts else None
        final = hits == 1
    if not this_time:
        _log_skip(store, sig, "volume step cannot express the partial plan")
        return
    try:
        if final:
            res = bridge_post("/close", {"ticket": pos.get("ticket")}, timeout=15)
        else:
            res = bridge_post("/partial_close",
                              {"ticket": pos.get("ticket"), "volume": this_time},
                              timeout=15)
            # breakeven right after the first partial (actual entry price)
            if hits == 0:
                try:
                    bridge_post("/modify_sl",
                                {"ticket": pos.get("ticket"), "sl": float(fill)},
                                timeout=15)
                except Exception:
                    pass
    except Exception as exc:
        _log_skip(store, sig, f"partial close failed: {type(exc).__name__}")
        return
    if final:
        store.update("signals", sig["id"], {
            "execution_status": "MANAGED_CLOSED",
            "managed_note": f"final TP{hits + 1} hit - position closed"})
    store.update("signals", sig["id"], {"tp_hits": hits + 1})
    _notify(uid, "ENTRY", f"TP{hits + 1} banked" + (" - BE set" if hits == 0 else ""),
            f"{sig.get('strategy_name')} {sig.get('market')}: {'closed' if final else 'partial '}"
            f"{this_time if not final else 'position'} @ TP{hits + 1} "
            f"({tp:,.5g}).", sig_id)


def _close(store, uid, sig, pos, why) -> None:
    try:
        bridge_post("/close", {"ticket": pos.get("ticket")}, timeout=15)
    except Exception:
        pass
    store.update("signals", sig["id"], {"execution_status": "MANAGED_CLOSED",
                                        "managed_note": why})
    _notify(uid, "ENTRY", "Managed close",
            f"{sig.get('strategy_name')} {sig.get('market')}: position closed - "
            f"{why}.", str(sig.get("signal_id") or sig.get("id")))


def _friday_flat(store, uid, sig, positions, orders) -> None:
    """Friday 20:00 UTC: close every NEW BOOK position and cancel its pendings
    (guide section 4). Idempotent: acts only while something is still open."""
    sid = str(sig.get("strategy_id"))
    sig_id = str(sig.get("signal_id") or sig.get("id"))
    acted = False
    if sig.get("execution_status") == "PENDING_PLACED":
        t = sig.get("pending_ticket")
        if any(str(o.get("ticket")) == str(t) for o in orders):
            try:
                bridge_post("/cancel_order", {"ticket": t}, timeout=15)
                acted = True
            except Exception:
                pass
        store.update("signals", sig["id"], {"execution_status": "SKIPPED_LIMIT_EXPIRED",
                                            "managed_note": "Friday 20:00 UTC cutoff"})
        acted = True
    pos = _find_position(positions, sig_id)
    if pos is not None:
        _close(store, uid, sig, pos, "Friday 20:00 UTC close (guide section 4)")
        acted = True
    if acted:
        _notify(uid, "ENTRY", "Friday flat executed",
                f"{sig.get('strategy_name')}: Friday 20:00 UTC close-all rule "
                "applied - no new entries until the next eligible session.",
                sig_id)
