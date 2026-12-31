"""Execution routing: off | manual (user's PC connector) | vps bridge.

Two execution transports, one policy:
  * vps    - cloud calls the user's Windows-VPS bridge over HTTP (MT5_BRIDGE_URL).
  * manual - the user runs the ForexMind connector on ANY Windows PC where the
             MT5 terminal is open. The connector DIALS OUT to the cloud
             (no router ports needed), picks up queued orders, executes them
             through MT5 and pushes fills + deal history back. A pairing code
             (Settings) binds the connector to the account.

Shared safety rails: kill switch, daily cap, risk cap, TP level. Every
failure degrades to "signal only" with an honest activity log.
"""
from __future__ import annotations

import contextvars
import math
import os
import secrets
import threading
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import requests

from ..config import settings
from ..db.store import get_store
from ..notifications.service import notify
from .pretrade import planned_rr as _planned_rr, validate_order

MAGIC = 20260914          # identifies ForexMind trades on the MT5 account
CONNECTOR_TIMEOUT_S = 90  # connector considered offline after this many seconds
COMMAND_TTL_S = 900       # queued manual orders expire after 15 min offline

PIP_SIZE = {"EURUSD": 0.0001, "GBPUSD": 0.0001, "USDJPY": 0.01, "XAUUSD": 0.1,
            "XAGUSD": 0.01, "NAS100": 1.0}
# USD per pip per 1.0 lot. XAGUSD: 5,000 oz contract -> $50 per 0.01 pip.
# NAS100: Exness 1 lot = 1 index contract -> $1 per 1.0 point.
# An instrument missing from BOTH tables cannot be sized (calc_lot returns
# 0.0) and the pre-trade validator refuses the order loudly - never a
# silent 0.01-lot fallback.
# POSTMORTEM 2026-10-30: NAS100 carried the OLD Exness value ($1/point/lot);
# on AquaFunded 1 NAS100 lot = $10 per 1.0 point (proven by deal #41479978:
# 0.26 lots x 101.47 pts = -$263.82). Sizing now prefers the broker's OWN
# contract values from bridge /symbol_info (see _pip_value_usd) - this
# table is only the fallback when the bridge cannot answer. USDJPY pip
# value is quote-dependent (~$6.3 at 158) - broker truth always wins.
PIP_VALUE = {"EURUSD": 10.0, "GBPUSD": 10.0, "USDJPY": 6.3, "XAUUSD": 10.0,
             "XAGUSD": 50.0,
             "NAS100": 10.0}   # USD per pip per 1.0 lot (fallback only)
LOT_STEP = 0.01
MODES = ("off", "manual", "vps")

_lock = threading.Lock()


# ---------------------------------------------------------------------------
# lot sizing (same math as the app's Position Size card)
# ---------------------------------------------------------------------------
_symbol_info_cache: dict = {}


def _pip_value_usd(market: str):
    """USD per 1.0 PIP_SIZE-unit per 1.0 lot - from the BROKER ONLY
    (bridge /symbol_info: tick value/size are the contract truth the
    owner's reference manager uses). Returns None when the bridge cannot
    answer: sizing then FAILS CLOSED (no order) because a stale static
    table is exactly what breached the account on 2026-10-30. Cache 5 min."""
    import time as _t
    now = _t.time()
    hit = _symbol_info_cache.get(market)
    if hit and now - hit[1] < 300:
        return hit[0]
    val = None
    try:
        info = bridge_get(f"/symbol_info?market={market}", timeout=4) or {}
        tv, ts = info.get("trade_tick_value"), info.get("trade_tick_size")
        pip = PIP_SIZE.get(market)
        if tv and ts and pip and float(ts) > 0:
            val = (float(tv) / float(ts)) * float(pip)   # USD per pip per lot
    except Exception:
        val = None
    _symbol_info_cache[market] = (val, now)
    return val


def _risk_usd_of(market: str, entry: float, sl: float, lots: float):
    """True dollar risk of an order at the broker's own contract values
    (None when the broker cannot be asked)."""
    pip = PIP_SIZE.get(market)
    pv = _pip_value_usd(market)
    if not pip or not entry or not sl or not lots or pv is None:
        return None
    return (abs(entry - sl) / pip) * pv * lots


def calc_lot(market: str, entry: float, sl: float, balance: float, risk_pct: float) -> float:
    """Risk-% position size. Returns 0.0 when the instrument is unknown or an
    input is unusable - the caller (pre-trade validator) must REFUSE the
    order loudly instead of silently trading a 0.01-lot fallback."""
    pip = PIP_SIZE.get(market)
    if pip is None or entry <= 0 or sl <= 0 or balance <= 0 or risk_pct <= 0:
        return 0.0
    pip_value = PIP_VALUE.get(market)
    if pip_value is None and market == "USDJPY":
        pip_value = 1000.0 / entry
    if not pip_value:
        return 0.0
    pips = abs(entry - sl) / pip
    if pips <= 0:
        return 0.0
    raw = (balance * risk_pct / 100.0) / (pips * pip_value)
    # epsilon guards the float edge (0.049999... must floor to 0.05, not 0.04)
    return max(LOT_STEP, math.floor(raw * 100 + 1e-9) / 100)


# ---------------------------------------------------------------------------
# risk lot-mode (user setting: low / medium / high)
# medium = exactly the previous behavior; the multiplier scales the computed
# lot AFTER the risk-% math, floored to the broker step (never below 0.01)
# ---------------------------------------------------------------------------
LOT_MODE_MULT = {"low": 0.5, "medium": 1.0, "high": 1.5}

# Broker-validity guards (NOT strategy changes): orders the broker would
# reject anyway (stop too close -> retcode 10016 'Invalid stops', seen live
# on SIG-20260921-007 with a 2.2-pip SL) never go out; and the risk-% lot
# math on a tiny SL can explode (0.77 lots) - a hard cap keeps that sane.
# Trail strategies: exits are the managed trail + time exit - NO fixed TP
# by rule (owner Pine 2026-10-24). Orders for these go out without a TP
# (the bridge sends tp=0.0 to MT5) and the trade manager owns the exits.
TRAIL_ONLY_STRATEGIES = {"strategy_trendbreak_v2"}
# PINSTRIPE V6 (owner locked rules 2025): TP1 partials are ladder-managed;
# the broker ticket carries the FINAL target TP2.
PINSTRIPE_TP2_STRATEGIES = {"strategy_hybrid_crt_tbs", "strategy_fade_crt_ext"}
# OWNER 2026-11-11 (prop-firm directive): the invented 6-pip minimum is
# REMOVED. A signal executes with its own SL/TP; the only stop-distance
# rule left is the BROKER's own live stops level (retcode 10016 truth)
# - used purely to predict a bounce, never to invent a tighter rule.

def _broker_min_stop_price(market: str) -> Optional[float]:
    """Live broker minimum stop distance in PRICE units (trade_stops_level
    points x point) straight from the bridge's symbol_info. None when the
    bridge cannot answer - the caller then EXECUTES (the broker's own
    /execute validation has the final word; a bounce would be announced,
    never silent)."""
    try:
        d = bridge_get(f"/symbol_info?market={market}", timeout=6) or {}
        pts = float(d.get("trade_stops_level") or 0)
        point = float(d.get("point") or 0)
        if pts > 0 and point > 0:
            return pts * point
    except Exception:
        pass
    return None


def _stop_too_tight(entry: float, sl: float, pip: Optional[float],
                    market: str) -> tuple:
    """(too_tight, broker_min_pips). The ONLY stop-distance rule left:
    refuse ONLY when the broker's OWN live stops level (floored at 0.1 pip
    for sanity) says the order would bounce (retcode 10016). No broker
    truth -> execute; the broker decides and any bounce is announced."""
    if not pip:
        return False, None
    dist = abs(float(entry) - float(sl))
    b = _broker_min_stop_price(market)
    if b is None:
        return False, None
    min_dist = max(b, 0.1 * pip)
    return dist < min_dist, min_dist / pip
MAX_LOTS = float(os.getenv("EXECUTION_MAX_LOTS", "1.0"))
# OWNER RULE 2026-11-02: when a stop is too wide to size at the user's
# dollar setting (required lot < 0.01), the trade is still TAKEN at the
# broker minimum lot if its true risk fits under this cap; only wider
# stops are refused. Normal orders keep the 1.35x rule ($67.50 at $50).
MIN_LOT_RISK_CAP_USD = float(os.getenv("EXECUTION_MIN_LOT_RISK_CAP", "80"))


def _lot_mode(user_id: str) -> str:
    try:
        docs = get_store().list("settings", filters={"userId": user_id, "kind": "risk"}, limit=1)
        mode = str((docs[0] if docs else {}).get("lot_mode") or "medium").lower()
        return mode if mode in LOT_MODE_MULT else "medium"
    except Exception:
        return "medium"


def apply_lot_mode(lots: float, mode: str) -> float:
    mult = LOT_MODE_MULT.get(mode, 1.0)
    return max(LOT_STEP, math.floor(lots * mult * 100 + 1e-9) / 100)


# ---------------------------------------------------------------------------
# goals doc + kill switch + mode
# ---------------------------------------------------------------------------
def _goals_doc(user_id: str) -> Optional[dict]:
    docs = get_store().list("agent_goals", filters={"userId": user_id}, limit=1)
    return docs[0] if docs else None


def _goals_update(user_id: str, patch: dict) -> None:
    store = get_store()
    doc = _goals_doc(user_id)
    if doc:
        store.update("agent_goals", doc["id"], patch)
    else:
        store.create("agent_goals", {"userId": user_id, **patch})


def execution_enabled(user_id: str) -> bool:
    """Kill switch. SAFE DEFAULT: blocked (spec: EXECUTION_KILL_SWITCH=true).
    Users with no explicit setting are treated as killed."""
    if exec_hard_off():
        return False
    return bool((_goals_doc(user_id) or {}).get(
        "execution_enabled", not settings.execution_kill_switch_default))


def set_execution_enabled(user_id: str, enabled: bool) -> None:
    _goals_update(user_id, {"execution_enabled": enabled})


def user_mode(user_id: str) -> str:
    """Execution mode for a user. VPS-bridge execution and the master
    account view are OWNER-ONLY (multi-user privacy, 2026-10-01): every
    other account is signals-only - the env default must never silently
    attach the shared bridge account to someone else's dashboard."""
    if exec_hard_off():
        return "off"
    mode = (_goals_doc(user_id) or {}).get("execution_mode")
    if mode == "mt5_bridge":        # legacy env name
        mode = "vps"
    if mode in MODES:
        if mode == "vps" and user_id != settings.owner_user_id:
            return "off"
        return mode
    if user_id != settings.owner_user_id:
        return "off"                # env default is owner-only
    return "vps" if settings.execution_mode == "mt5_bridge" else "off"


def set_mode(user_id: str, mode: str) -> str:
    if mode not in MODES:
        raise ValueError(f"unknown mode {mode}")
    if mode == "vps":
        if user_id != settings.owner_user_id:
            raise PermissionError("VPS execution is reserved for the owner account")
        if not (settings.execution_mode == "mt5_bridge" and settings.bridge_url):
            raise PermissionError("VPS bridge not configured yet - finish the VPS setup first")
    _goals_update(user_id, {"execution_mode": mode})
    return mode


# ---------------------------------------------------------------------------
# pairing (manual connector)
# ---------------------------------------------------------------------------
def ensure_pairing_code(user_id: str) -> str:
    doc = _goals_doc(user_id) or {}
    code = doc.get("mt5_pairing_code")
    if code:
        return code
    code = f"FXM-{secrets.token_hex(2).upper()}-{secrets.token_hex(2).upper()}"
    _goals_update(user_id, {"mt5_pairing_code": code})
    return code


def user_for_pairing(code: str) -> Optional[str]:
    if not code:
        return None
    docs = get_store().list("agent_goals", filters={"mt5_pairing_code": code}, limit=1)
    return docs[0].get("userId") if docs else None


def _connector_seen(user_id: str) -> Optional[float]:
    return (_goals_doc(user_id) or {}).get("mt5_connector_seen")


def connector_online(user_id: str) -> bool:
    seen = _connector_seen(user_id)
    return bool(seen and (time.time() - seen) < CONNECTOR_TIMEOUT_S)


def _touch_connector(user_id: str, machine: Optional[str] = None,
                     account: Optional[dict] = None) -> None:
    patch: Dict[str, Any] = {"mt5_connector_seen": time.time()}
    if machine:
        patch["mt5_connector_machine"] = machine[:80]
    if account:
        patch["mt5_account"] = account
        # a real connector with a real MT5 account just said hello - that IS
        # the verification (the old gate read mt5_verified but NOTHING ever
        # set it, so the admin enable path could never pass its checks)
        patch["mt5_verified"] = True
    _goals_update(user_id, patch)


# ---------------------------------------------------------------------------
# caps
# ---------------------------------------------------------------------------
def _executed_today(user_id: str) -> int:
    day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    docs = get_store().list("signals", filters={"userId": user_id, "day": day}, limit=200)
    return sum(1 for d in docs if d.get("mt5_ticket") or d.get("mt5_command_id"))


def _emit(user_id: Optional[str], kind: str, stage: str, market: Optional[str] = None,
          signal: Optional[dict] = None, ticket: Optional[int] = None,
          detail: str = "", latency_ms: Optional[float] = None,
          idempotency_key: Optional[str] = None) -> None:
    """Lifecycle-ledger append (Phase 4). Never raises, never blocks."""
    try:
        from .ledger import emit
        emit(user_id, kind, stage, market=market,
             signal_id=(signal or {}).get("signal_id"),
             signal_doc_id=(signal or {}).get("id"),
             ticket=ticket, detail=detail, latency_ms=latency_ms,
             idempotency_key=idempotency_key or (signal or {}).get("_idempotency_key"))
    except Exception:
        pass


def _log(msg: str, market: Optional[str] = None, kind: str = "EXEC") -> None:
    get_store().create("agent_activity", {"userId": None, "kind": kind,
                                          "message": msg, "market": market})


# ---------------------------------------------------------------------------
# bridge transport (vps mode)
# ---------------------------------------------------------------------------
# Unset on the legacy path, so slot 1 keeps using MT5_BRIDGE_URL.
# Fan-out sets it inside the worker thread for that account only.
_bridge_ctx: contextvars.ContextVar = contextvars.ContextVar("fxm_bridge", default=None)


_reg_cache = {"at": 0.0, "url": None}


def registered_bridge_url() -> Optional[str]:
    """Latest URL the bridge posted, if it is less than 15 minutes old.

    MT5_BRIDGE_URL remains the fallback. A store error returns None so the
    env var is used. The result is cached for 30 seconds.
    """
    import time as _t
    now = _t.time()
    if now - float(_reg_cache["at"]) < 30:
        return _reg_cache["url"]
    url = None
    try:
        doc = get_store().get("settings", "bridge_registration") or {}
        raw = str(doc.get("url") or "").strip().rstrip("/")
        stamp = doc.get("at")
        fresh = False
        if raw.startswith("http://") or raw.startswith("https://"):
            if stamp:
                from datetime import datetime as _dt
                age = now - _dt.fromisoformat(str(stamp).replace("Z", "+00:00")).timestamp()
                fresh = 0 <= age <= 900
            else:
                fresh = False
        if fresh:
            url = raw
    except Exception:
        url = None
    _reg_cache["at"] = now
    _reg_cache["url"] = url
    return url


def exec_hard_off() -> bool:
    """ENV gate above every per-user DB setting (2026-12-06). Orders/SL moves/
    closes are only possible when ALL of: SIGNALS_ONLY!=1,
    EXECUTION_MODE=mt5_bridge, EXECUTION_KILL_SWITCH=false, and a bridge URL
    is set (env, or a fresh registration)."""
    return bool(settings.signals_only
                or (settings.execution_mode or "off").strip().lower() != "mt5_bridge"
                or settings.execution_kill_switch_default
                or not (settings.bridge_url or registered_bridge_url()))


def _db_ok() -> bool:
    """Fail-closed probe: no order unless the database answers right now
    (a silent [] from a dead Supabase must never look like 'no limits')."""
    try:
        st = get_store()
        prim = getattr(st, "primary", st)
        if hasattr(prim, "_url") and hasattr(prim, "_headers") and hasattr(prim, "base"):
            r = requests.get(prim._url("agent_goals", {"select": "id", "limit": "1"}),
                             headers=prim._headers(), timeout=6)
            return r.status_code == 200
        st.list("agent_goals", limit=1)
        return True
    except Exception:
        return False


def _bridge_target() -> tuple:
    ctx = _bridge_ctx.get()
    if ctx and ctx.get("url"):
        return ctx["url"], ctx.get("token") or settings.bridge_token
    return registered_bridge_url() or settings.bridge_url, settings.bridge_token


def _headers() -> Dict[str, str]:
    _url, token = _bridge_target()
    return {"X-Bridge-Token": token, "Content-Type": "application/json"}


def bridge_get(path: str, timeout: int = 8) -> Optional[dict]:
    url, _token = _bridge_target()
    if not url or settings.signals_only:
        return None
    try:
        r = requests.get(f"{url}{path}", headers=_headers(), timeout=timeout)
        return r.json() if r.status_code == 200 else None
    except Exception:
        return None


def bridge_post(path: str, payload: dict, timeout: int = 15) -> Optional[dict]:
    url, _token = _bridge_target()
    if not url or exec_hard_off():
        return None
    try:
        r = requests.post(f"{url}{path}", headers=_headers(),
                          json=payload, timeout=timeout)
        try:
            body = r.json()
        except Exception:
            body = {}
        if not isinstance(body, dict):
            body = {}
        body.setdefault("http_status", r.status_code)
        return body
    except Exception as exc:
        return {"error": f"bridge unreachable: {type(exc).__name__}"}


def _registry_unprovisioned(exc: BaseException) -> bool:
    """Missing trading_accounts table. That is today's production shape
    until the owner runs the SQL, and it must keep the single-bridge path."""
    text = str(exc).lower()
    return ("pgrst205" in text or "could not find the table" in text
            or "does not exist" in text or "schema cache" in text
            or ("404" in text and "trading_accounts" in text))


def _order_retryable(res: Optional[dict]) -> bool:
    """Transport failures only. A parsed broker reject is terminal."""
    if res and res.get("ok"):
        return False
    if not res:
        return True
    if str(res.get("error") or "").startswith("bridge unreachable"):
        return True
    code = res.get("http_status")
    if code is None:
        return False
    try:
        return int(code) >= 500
    except (TypeError, ValueError):
        return False


def broker_already_filled(signal_id: Optional[str], magic: int) -> tuple:
    """(fill_or_None, checked). checked is False when the terminal could not be read.

    A retry is allowed only when checked is True and fill is None.
    Comment match uses the same 31-character MT5 limit as the order itself."""
    comment = (signal_id or "")[:31]
    if not comment:
        return None, False
    pos = bridge_get("/positions", timeout=5)
    if pos is None:
        return None, False
    for p in pos.get("positions") or []:
        if (str(p.get("comment") or "")[:31] == comment
                and int(p.get("magic") or 0) == int(magic)):
            return {"ok": True, "duplicate": True, "ticket": p.get("ticket"),
                    "position_id": p.get("ticket"), "volume": p.get("volume"),
                    "price": p.get("price_open"), "symbol": p.get("symbol")}, True
    since = int(time.time()) - 48 * 3600
    deals = bridge_get(f"/deals?since={since}", timeout=8)
    if deals is None:
        return None, False
    for d in deals.get("deals") or []:
        # DEAL_ENTRY_IN is 0. A matching exit deal is not this order.
        if int(d.get("entry") or 0) != 0:
            continue
        if (str(d.get("comment") or "")[:31] == comment
                and int(d.get("magic") or 0) == int(magic)):
            return {"ok": True, "duplicate": True,
                    "ticket": d.get("order") or d.get("position_id"),
                    "position_id": d.get("position_id"),
                    "volume": d.get("volume"), "price": d.get("price"),
                    "symbol": d.get("symbol")}, True
    return None, True


def submit_order(payload: dict, signal_id: Optional[str], magic: int) -> Optional[dict]:
    """POST /execute. On a transport failure, look for the comment on the
    terminal before any retry. At most two retries. A broker reject is not retried."""
    res = bridge_post("/execute", payload)
    if not _order_retryable(res):
        return res
    for _ in range(2):
        found, checked = broker_already_filled(signal_id, magic)
        if found:
            return found
        if not checked:
            out = dict(res or {})
            out["unknown"] = True
            return out
        res = bridge_post("/execute", payload)
        if not _order_retryable(res):
            return res
    found, checked = broker_already_filled(signal_id, magic)
    if found:
        return found
    out = dict(res or {})
    out["unknown"] = True
    return out


# ---------------------------------------------------------------------------
# execution entry point (called by the signal engine)
# ---------------------------------------------------------------------------
_exec_lock = threading.Lock()


# OWNER DIRECTIVE 2026-10-28 (supersedes the reject-don't-repair drift rule
# for market movement): "Once the signal is generated it should be entered.
# The app should just make sure to calculate the SL and TP the right way."
# Strategies fire rarely, so a generated signal is NEVER refused and NEVER
# cancelled for spread/slippage/market drift: the entry is re-anchored to
# the live price with the strategy's stop/TP distances preserved exactly
# (structure + R:R intact), and the lot is sized from the real fill price
# so the $ risk matches the configured risk-% precisely. Structural
# validation (sides, spec R:R, strategy lifecycle, caps) still refuses
# genuinely broken orders - that is correctness, not a missed trade.


def _live_quote(market: str) -> Optional[dict]:
    """Live bid/ask from the terminal, read at execution time (bridge /quote).
    None -> the caller falls back to signal-price sizing (old behaviour);
    a missing quote must never block the flow, the post-fill net still holds."""
    try:
        q = bridge_get(f"/quote?market={market}", timeout=5) or {}
        bid, ask = float(q.get("bid") or 0), float(q.get("ask") or 0)
        if bid > 0 and ask > 0 and ask >= bid:
            return {"bid": bid, "ask": ask}
    except Exception:
        pass
    return None


def _reject_pretrade(store, signal: dict, user_id: str, market: str,
                     code: str, reason: str) -> None:
    """Record a pre-trade refusal loudly: signal status, ledger, activity,
    Telegram. The order is never sent and never silently repaired."""
    try:
        if signal.get("id"):
            store.update("signals", signal["id"], {
                "execution_status": "REJECTED_PRETRADE",
                "mt5_note": f"{code}: {reason}"[:200]})
        _log(f"Order REFUSED by pre-trade validation - {code}: {reason}",
             market, kind="EXEC_WARN")
        _emit(user_id, "ENTRY", "SKIPPED", market=market, signal=signal,
              detail=f"pre-trade {code}: {reason}"[:160])
        from ..notifications.fmt import ctx_line
        notify(user_id, "EXECUTION_SKIPPED",
               f"⚠️ ORDER REFUSED - {market} {signal.get('direction')}",
               f"{ctx_line(signal)}\n"
               f"Reason: {code}\n{reason}\n"
               "No trade was placed - the account stays protected.",
               meta={"telegram_important": True},
               signal_id=signal.get("id"))
    except Exception:
        pass


def _strategy_entry_gates(store, user_id: str, signal: dict, market: str,
                          sr: dict) -> tuple:
    """FINAL BOOK gates (owner guide 2026-11-17, sections 0 + 4.2 + 4.3) -
    ALWAYS on for every registered strategy, ALL fail-closed:
      (a) one open position per SYMBOL across strategies (guide section 0)
      (b) spread cap - per market when the rule carries a by-market map
          (FXFADE: EURUSD 0.00024 / GBPUSD 0.00030 / USDJPY 0.030)
      (c) account-wide daily loss counter (Balanced: 2 losing exits)
      (d) the open-risk gate (section 4.3): new_risk + open_risk must fit
          min($250 - $10 - today's P&L, room above the $4,500 floor);
          if the room is below 25% of the intended size -> SKIP, else the
          room is stashed on the signal and sizing caps at it."""
    import pandas as _pd

    def _pos_market(p: dict) -> Optional[str]:
        # resolve an open position to the APP market: the ticket comment is
        # the signal_id -> the signal doc carries the market; else the
        # broker symbol's prefix (XAUUSD.m / EURUSDm / ...).
        c = str(p.get("comment") or "").strip()
        if c:
            doc = store.list("signals", filters={"signal_id": c}, limit=1)
            if doc and doc[0].get("market"):
                return str(doc[0]["market"])
        sym = str(p.get("symbol") or p.get("app_market") or "").upper()
        for m in ("XAUUSD", "EURUSD", "GBPUSD", "USDJPY", "NAS100"):
            if sym.startswith(m):
                return m
        return None

    # (a) one open position per symbol
    try:
        data = bridge_get("/positions", timeout=8) or {}
        positions = list(data.get("positions") or [])
        open_same = sum(1 for p in positions if _pos_market(p) == market)
    except Exception as exc:
        return False, "POSITION_CHECK_FAILED", (
            f"open-position check could not run ({type(exc).__name__}) - refusing fail-closed")
    if open_same >= 1:
        return False, "MAX_OPEN_POSITIONS", (
            f"{market} already has {open_same} open position(s) - one open "
            "position per symbol (guide section 0)")

    # (b) spread cap
    cap = ((sr.get("max_spread_usd_by_market") or {}).get(market)
           or sr.get("max_spread_usd") or 0)
    if cap > 0:
        try:
            q = bridge_get(f"/quote?market={market}", timeout=8) or {}
            bid, ask = float(q.get("bid") or 0), float(q.get("ask") or 0)
            spr = ask - bid
            if spr <= 0:
                return False, "QUOTE_UNUSABLE", (
                    f"live quote unusable (bid {bid}, ask {ask}) - refusing fail-closed")
            if spr > cap:
                return False, "SPREAD_TOO_WIDE", (
                    f"live spread {spr:.5f} > the {cap:.5f} cap (guide sections 3.x)")
        except Exception as exc:
            return False, "QUOTE_UNAVAILABLE", (
                f"live quote unavailable ({type(exc).__name__}) - refusing fail-closed")

    # (c)+(d) need today's closed P&L (account-wide)
    today = _pd.Timestamp.utcnow().strftime("%Y-%m-%d")
    todays = store.list("signals", filters={"userId": user_id, "day": today},
                        limit=500) or []
    day_pl, day_losses = 0.0, 0
    for d in todays:
        if not d.get("completed"):
            continue
        pl = float(d.get("mt5_pl") or 0.0)
        day_pl += pl
        if pl < 0:
            day_losses += 1

    # (e) NEW BOOK v2 PORTFOLIO CAPS (IMPLEMENTATION_GUIDE-2.md section 3):
    # shared-account limits the modules cannot enforce themselves - all
    # fail-closed, rejected signals are dropped (never queued).
    from ..risk.strategy_rules import (PORTFOLIO_RULES, NEW_BOOK_IDS,
                                       DARK_VENUS_V2_GROUP, R16_R15_BASE_RISK)
    _sid = str(signal.get("strategy_id") or "")
    if _sid in NEW_BOOK_IDS:
        _nowutc = _pd.Timestamp.now(tz="UTC")
        if _nowutc.weekday() == 4:               # Friday cutoffs (guide section 4)
            _hm = _nowutc.hour * 60 + _nowutc.minute
            _cutoff = 1080 if _sid in DARK_VENUS_V2_GROUP else 1200   # 18:00 / 20:00
            if _sid not in ("strategy_r15_noise_us100", "strategy_r15_noise_btcusd",
                            "strategy_r3_rsi2_daily_v2") and _hm >= _cutoff:
                return False, "FRIDAY_CUTOFF", (
                    f"Friday {_cutoff // 60:02d}:{_cutoff % 60:02d} UTC entry cutoff "
                    "(no new entries until the next eligible session)")
        if len(positions) >= int(PORTFOLIO_RULES["max_open_trades"]):
            return False, "PORTFOLIO_MAX_TRADES", (
                f"{len(positions)} open positions (max "
                f"{PORTFOLIO_RULES['max_open_trades']} incl. pendings, guide section 3.1) - skip")
        if day_pl <= float(PORTFOLIO_RULES["daily_stop_usd"]):
            return False, "PORTFOLIO_DAILY_STOP", (
                f"UTC-day realized P/L {day_pl:+.2f} <= "
                f"{PORTFOLIO_RULES['daily_stop_usd']:.2f} - no new trades until 00:00 UTC "
                "(guide section 3.5)")
        if _sid in DARK_VENUS_V2_GROUP:
            _dv_pl = sum(float(d.get("mt5_pl") or 0.0) for d in todays
                         if d.get("completed")
                         and d.get("strategy_id") in DARK_VENUS_V2_GROUP)
            if _dv_pl <= float(PORTFOLIO_RULES["dark_venus_daily_stop_r"]) * R16_R15_BASE_RISK:
                return False, "DARK_VENUS_DAILY_STOP_R", (
                    f"Dark Venus day P/L {_dv_pl:+.2f} <= -3R - no new DV trades today "
                    "(guide section 3.6)")

    # (c) daily loss counter (Balanced: stop after 2 losing exits)
    max_losses = int(sr.get("daily_max_losses") or 0)
    if max_losses and day_losses >= max_losses:
        return False, "DAILY_MAX_LOSSES", (
            f"{day_losses} losing exits today (max {max_losses}) - "
            "no new entries today (guide section 4.2)")

    # (d) the open-risk gate (guide section 4.3) - always on
    try:
        acct = bridge_get("/account", timeout=8) or {}
        equity = float(acct.get("equity") or 0.0)
    except Exception as exc:
        return False, "ACCOUNT_CHECK_FAILED", (
            f"account check could not run ({type(exc).__name__}) - refusing fail-closed")
    intended = float(sr.get("risk_usd") or 0.0) * \
        float(signal.get("risk_weight") or sr.get("risk_weight") or 1.0)
    try:  # match what sizing will actually send (boost aware)
        _accts = store.list("trading_accounts", filters={"userId": user_id,
                                                         "is_active": True}, limit=1)
        _pr = (_accts[0].get("prop_rules") or {}) if _accts else {}
        _start = float(_pr.get("account_start_balance") or 0)
        _boost_at = float(sr.get("boost_after_profit_usd") or 0)
        if _boost_at > 0 and _start > 0 and equity >= _start + _boost_at:
            intended *= float(sr.get("boost_mult") or 1.5)
    except Exception:
        pass
    open_risk = 0.0
    for p in positions:
        try:
            lots = float(p.get("volume") or 0)
            pe = float(p.get("price_open") or 0)
            psl = float(p.get("sl") or 0)
            pm = _pos_market(p)
            if lots > 0 and pe > 0 and psl > 0 and pm:
                open_risk += float(_risk_usd_of(pm, pe, psl, lots) or 0.0)
        except Exception:
            pass
    allowed = min(240.0 - day_pl, equity - 4500.0)
    if _sid in NEW_BOOK_IDS:
        # guide section 3.2: max INITIAL open risk $60 across open + pending
        allowed = min(allowed, float(PORTFOLIO_RULES["max_open_risk_usd"]) - open_risk)
    if intended <= 0:
        return True, "", ""
    if allowed <= 0 or allowed < 0.25 * intended:
        return False, "OPEN_RISK_GATE", (
            f"open-risk gate: room {allowed:.2f} USD vs intended {intended:.2f} USD "
            f"(open risk {open_risk:.2f}, day P&L {day_pl:+.2f}, equity {equity:.2f}) - "
            "below 25% of the normal size -> SKIP (guide section 4.3)")
    signal["risk_room_usd"] = round(allowed, 2)   # sizing caps at this
    return True, "", ""



def _closed_trades_for_sizing(store, user_id: str) -> list:
    """Closed-trade records for equity_sizing_v2.risk_for_candidate (guide
    section 3): one record per FULLY closed trade with strategy_id, UTC
    closed_at, net_pnl_usd, initial risk_usd, size_multiplier. Built from
    completed signal docs of the NEW BOOK only (the helper raises on
    unknown strategy ids). Demo/live histories are account-scoped."""
    from ..risk.strategy_rules import NEW_BOOK_IDS as _NB
    out = []
    for d in store.list("signals", filters={"userId": user_id}, limit=1000) or []:
        sid = str(d.get("strategy_id") or "")
        if sid not in _NB or not d.get("completed"):
            continue
        try:
            out.append({
                "strategy_id": sid,
                "closed_at": str(d.get("closed_at") or d.get("updated_at")
                                 or d.get("created_at") or ""),
                "net_pnl_usd": float(d.get("mt5_pl") or 0.0),
                "risk_usd": float(d.get("risk_usd_at_signal") or 30.0),
                "size_multiplier": float(d.get("size_multiplier") or 1.0),
            })
        except Exception:
            continue
    return out


def portfolio_emergency_guard() -> None:
    """IMPLEMENTATION_GUIDE-2.md section 3.7: if the combined loss of the
    LOSING open positions reaches $90, close ALL positions and cancel
    pendings BEFORE the firm's $100 floating-loss limit. Runs on the
    scheduler tick; silent no-op when execution is off or unreachable.
    Broker SLs stay on every trade; the engine daily wall (-$200) and the
    $4,500 static floor keep their own independent checks."""
    try:
        if exec_hard_off() or settings.execution_mode != "mt5_bridge":
            return
        uid = settings.owner_user_id
        if user_mode(uid) != "vps":
            return
        data = bridge_get("/positions", timeout=8) or {}
        positions = list(data.get("positions") or [])
        if not positions:
            return
        losing = sum(min(float(p.get("profit") or 0.0), 0.0) for p in positions)
        if losing > -90.0:
            return
        closed = []
        for p in positions:
            try:
                res = bridge_post("/close", {"ticket": p.get("ticket")}, timeout=15)
                closed.append({"ticket": p.get("ticket"),
                               "ok": bool((res or {}).get("ok"))})
            except Exception:
                closed.append({"ticket": p.get("ticket"), "ok": False})
        try:
            notify(uid, "EMERGENCY_FLAT",
                   "EMERGENCY FLAT - floating-loss guard hit",
                   f"Combined losing P/L reached {losing:,.2f} USD (limit -90). "
                   f"{sum(1 for c in closed if c['ok'])}/{len(positions)} position(s) "
                   "closed. No new entries until the daily stop resets at 00:00 UTC.",
                   meta={"telegram_important": True})
        except Exception:
            pass
        _log(f"EMERGENCY FLAT: losing {losing:+.2f} USD - close-all fired "
             f"({closed}).", kind="EXEC_WARN")
    except Exception:
        pass


def _setup_already_sent(store, signal: dict) -> Optional[str]:
    """One broker order per unique setup (market + direction + candle), no
    matter how many user copies of the signal exist.

    2026-09-21 incident: multi-user signal delivery gives EVERY user their own
    signal doc (by design), and every VPS-mode copy executed on the ONE shared
    bridge account -> every Sunday-open signal was placed TWICE at the broker
    (7s apart, same signal_id comment). Only the account resource is shared:
    in manual-PC mode each user's own connector still executes their copy.
    """
    market, direction = signal.get("market"), signal.get("direction")
    candle_time = str(signal.get("candle_time") or "")
    if not market or not direction or not candle_time:
        return None     # incomplete key -> never block on guesses
    # PINSTRIPE V6 rule 7 (owner 2026-10-25): strategies run INDEPENDENTLY
    # and may trade the same pair at the same time - the dedup key is
    # therefore per STRATEGY (same-setup re-sends of one strategy's signal
    # remain blocked; a different strategy's setup on the same candle is a
    # legitimate independent trade).
    docs = store.list("signals", filters={
        "market": market, "direction": direction, "candle_time": candle_time,
        "strategy_id": signal.get("strategy_id")},
        limit=20)
    for s in docs:
        if s.get("id") == signal.get("id"):
            continue
        if s.get("execution_status") in ("SUBMITTED", "FILLED", "EXECUTING"):
            return str(s.get("signal_id") or s.get("id"))
    return None


def execute_signal(signal: dict, user_id: str) -> None:
    """Route a qualifying signal to the active execution transport.

    Never raises; writes execution_status back onto the signal doc."""
    if exec_hard_off():
        try:
            if signal.get("id"):
                get_store().update("signals", signal["id"], {
                    "execution_status": "SIGNALS_ONLY",
                    "mt5_note": "Execution disabled by env - no order is sent"})
        except Exception:
            pass
        return
    if not _db_ok():
        print(f"[execute] database unreachable - order for {signal.get('market')} "
              f"{signal.get('id')} NOT sent (fail-closed)", flush=True)
        return
    # Final-build section 19: the signal may only touch the user's SELECTED
    # account. Resolve it server-side (never from the frontend) and refuse
    # when that account is disabled or disconnected.
    account_id = None
    fanout_targets = None
    try:
        from .fanout import decide
        kind, fanout_targets = decide(user_id, signal.get("strategy_id"), get_store())
    except Exception:
        kind = "legacy"
        fanout_targets = None
    if kind == "skip":
        if signal.get("id"):
            get_store().update("signals", signal["id"], {
                "execution_status": "SKIPPED_NO_ELIGIBLE_ACCOUNT",
                "mt5_note": "No account has trading on for this strategy"})
        _emit(user_id, "ENTRY", "SKIPPED", market=signal.get("market"),
              signal=signal, detail="no eligible account")
        return
    try:
        from ..api.routes_accounts import active_account
        acct = active_account(user_id)
    except Exception as exc:
        # A missing table is the pre-SQL production state: keep sending on
        # the single bridge. Any other read failure blocks the order.
        if not _registry_unprovisioned(exc):
            if signal.get("id"):
                get_store().update("signals", signal["id"], {
                    "execution_status": "SKIPPED_ACCOUNT_REGISTRY",
                    "mt5_note": "Account registry could not be read - order not sent"})
            _emit(user_id, "ENTRY", "SKIPPED", market=signal.get("market"),
                  signal=signal, detail=f"account registry unreadable ({type(exc).__name__})")
            return
        acct = None
    if acct and kind != "fanout":
        account_id = acct.get("id")
        if acct.get("mode") != "signals_only" and not acct.get("trading_enabled"):
            if signal.get("id"):
                get_store().update("signals", signal["id"], {
                    "execution_status": "SKIPPED_ACCOUNT_DISABLED",
                    "account_id": account_id,
                    "mt5_note": f"Account '{acct.get('label')}' has trading disabled"})
            _emit(user_id, "ENTRY", "SKIPPED", market=signal.get("market"),
                  signal=signal, detail="account trading disabled")
            return
        # Slots 2-5 are health-only on this path. Their orders go out in the
        # fan-out path, which returns before it reaches here. Never place
        # their order on the slot-1 terminal.
        if int(acct.get("bridge_slot") or 1) >= 2:
            if signal.get("id"):
                get_store().update("signals", signal["id"], {
                    "execution_status": "SKIPPED_SLOT_HEALTH_ONLY",
                    "account_id": account_id,
                    "mt5_note": "This slot is not the slot-1 bridge"})
            _emit(user_id, "ENTRY", "SKIPPED", market=signal.get("market"),
                  signal=signal, detail="slot >= 2 is not sent on the slot-1 bridge")
            return
        signal["account_id"] = account_id
        if signal.get("id"):
            get_store().update("signals", signal["id"],
                               {"account_id": account_id})

    mode = user_mode(user_id)
    if mode == "off":
        if signal.get("id"):
            get_store().update("signals", signal["id"], {
                "execution_status": "SKIPPED_ADVISORY_MODE",
                "mt5_note": "Execution mode is OFF - signal kept as advisory"})
        _emit(user_id, "ENTRY", "SKIPPED", market=signal.get("market"),
              signal=signal, detail="execution mode OFF")
        return   # advisory signals - honest default

    # Single-account engine: the bridge drives ONE Exness account (the
    # owner's).  Engine-executed trades must ALWAYS land in the owner's
    # journal (standing directive) - scans for any other user (demo/test)
    # stay advisory so two user contexts can never race for one position.
    if user_id != settings.owner_user_id:
        from ..core.permissions import trading_allowed
        allowed, why = trading_allowed(user_id)
        if not allowed:
            if signal.get("id"):
                get_store().update("signals", signal["id"], {
                    "execution_status": "SKIPPED_NOT_AUTHORIZED",
                    "mt5_note": f"Auto trading not authorized for this user ({why})"})
                _log(f"Execution skipped - auto trading not authorized ({why}). "
                     "Signal kept as advisory.", signal.get("market"))
                _emit(user_id, "ENTRY", "SKIPPED", market=signal.get("market"),
                      signal=signal, detail=f"not authorized ({why})")
                notify(user_id, "EXECUTION_SKIPPED",
                       f"NOT EXECUTED - {signal.get('market')} {signal.get('direction')}",
                       f"Auto trading is not authorized for this account ({why}). "
                       "An admin must approve and verify MT5 first.",
                       signal_id=signal.get("id"))
            return

    store = get_store()
    market = signal.get("market")

    if not execution_enabled(user_id):
        if signal.get("id"):
            store.update("signals", signal["id"], {
                "execution_status": "SKIPPED_KILL_SWITCH",
                "mt5_note": "Kill switch is ON - signal kept as advisory"})
        _log("Execution skipped - kill switch is ON (Settings). Signal is advisory only.", market)
        _emit(user_id, "ENTRY", "SKIPPED", market=market, signal=signal,
              detail="kill switch ON")
        return

    # Master spec sections 3/30: strategy lifecycle is a SERVER-side gate.
    # SLEEPING/RETIRED/CANDIDATE strategies may inform and research, but
    # NEVER touch MT5 - not via auto-execution, not via a manual take.
    from ..learning.versions import lifecycle_of
    _life = lifecycle_of(signal.get("strategy_id"))
    if _life != "LIVE":
        if signal.get("id"):
            store.update("signals", signal["id"], {
                "execution_status": "SKIPPED_LIFECYCLE",
                "mt5_note": f"Strategy lifecycle is {_life} - research only, execution blocked"})
        _log(f"Execution blocked - strategy lifecycle is {_life} (not LIVE). "
             "Signal is advisory/research only.", market)
        _emit(user_id, "ENTRY", "SKIPPED", market=market, signal=signal,
              detail=f"strategy lifecycle {_life}")
        return

    # Owner directive 2026-10-25: per-strategy RECORD-ONLY (research) mode.
    # The strategy keeps generating + recording signals so the owner can
    # judge validity, but NOTHING is sent to MT5 until it is switched back
    # to live - server-side, per strategy, never client-trusted.
    _sdoc = store.list("strategies",
                       filters={"id": signal.get("strategy_id")}, limit=1)
    if _sdoc and _sdoc[0].get("execution") == "record_only":
        if signal.get("id"):
            store.update("signals", signal["id"], {
                "execution_status": "SKIPPED_RECORD_ONLY",
                "mt5_note": "Strategy is in record-only research mode - "
                            "signal recorded, not executed"})
        _log(f"Execution blocked - {signal.get('strategy_id')} is in "
             "record-only research mode. Signal recorded for review.", market)
        _emit(user_id, "ENTRY", "SKIPPED", market=market, signal=signal,
              detail="strategy record-only (research)")
        return

    # LILFISH + PROP PACKAGE (owner 2026-12-31): package strategies route
    # through their account risk engine (engine-sized lots, engine gates,
    # persistent per-account trade manager). The legacy sizing/gate path
    # below NEVER sees a package strategy.
    try:
        from .accounts import package_dispatch
        _pkg = package_dispatch(signal, user_id, store)
        if _pkg is not None:
            return
    except Exception as _pkg_exc:
        # fail-closed: a broken package runtime must never fall through to
        # legacy percent sizing
        if signal.get("id"):
            store.update("signals", signal["id"], {
                "execution_status": "SKIPPED_PACKAGE_RUNTIME_ERROR",
                "mt5_note": f"package runtime error: {type(_pkg_exc).__name__}: {_pkg_exc}"})
        _log(f"Execution blocked - package runtime error: "
             f"{type(_pkg_exc).__name__}: {_pkg_exc}", market, kind="EXEC_WARN")
        return

    # NEW BOOK v2 managed mode (owner directive 2026-12-30 #1): the trade
    # manager owns LIMIT entries (staged -> placed -> filled -> partials/BE/
    # time exits) and RSI2's next-daily-open entry. Market strategies (DV,
    # R15) take the normal market path below - the manager then handles
    # their time exits. All states live on the signal doc (restart-safe).
    if _sdoc and _sdoc[0].get("execution") == "managed" \
            and signal.get("strategy_id") in (
                "strategy_r16_gold_choch_30m", "strategy_r15_noise_us100",
                "strategy_r15_noise_btcusd", "strategy_r3_tsmom_h1_limit_v2",
                "strategy_r3_rsi2_daily_v2", "strategy_dark_venus_fixed_h1_v2"):
        _ot = str((signal.get("metadata") or {}).get("order_type") or "MARKET")
        if _ot == "LIMIT":
            if signal.get("id"):
                store.update("signals", signal["id"], {
                    "execution_status": "PENDING_STAGED", "managed": True})
            _log(f"{market}: limit signal staged - the trade manager places it "
                 f"(expiry {((signal.get('metadata') or {}).get('limit_expires_utc'))}).",
                 market)
            return
        if signal.get("strategy_id") == "strategy_r3_rsi2_daily_v2":
            if signal.get("id"):
                store.update("signals", signal["id"], {
                    "execution_status": "OPEN_STAGED", "managed": True})
            _log(f"{market}: RSI2 signal staged for the next 00:00 UTC daily "
                 "open (guide section 4).", market)
            return
        signal["managed_market"] = True   # DV/R15: market now, managed exits

    # SS22/SS26: daily walls block automatic NEW entries only - the signal was
    # already generated, recorded and notified (EXTRA SIGNAL). Never the reverse.
    try:
        from ..engine.daily import is_entry_blocked
        blocked, breason, st = is_entry_blocked(user_id)
    except Exception:
        blocked, breason, st = False, None, {}
    if blocked:
        store.update("signals", signal["id"], {
            "execution_status": "EXTRA_SIGNAL_NOT_ENTERED",
            "entry_blocked_reason": breason,
            "daily_pl_at_signal": st.get("total_usd")})
        label = "profit target" if "profit target" in (breason or "") else "loss limit"
        _log(f"Automatic entry disabled - daily {label} reached "
             f"(today {st.get('total_usd', 0):+,.2f} USD). Signal kept as EXTRA.",
             market, kind="EXEC_WARN")
        cancel_pending_entries(user_id, breason or "daily wall")
        _enforce_on_loss_limit(user_id, st)
        return

    cap = _max_trades_per_day(user_id)
    if _executed_today(user_id) >= cap:
        if signal.get("id"):
            store.update("signals", signal["id"], {
                "execution_status": "SKIPPED_EXEC_DAILY_CAP",
                "mt5_note": f"Execution daily cap reached ({cap}/day)"})
        _log(f"Execution skipped - daily cap reached ({cap}/day).", market)
        _emit(user_id, "ENTRY", "SKIPPED", market=market, signal=signal,
              detail="daily cap reached")
        from ..notifications.fmt import ctx_line
        notify(user_id, "EXECUTION_SKIPPED",
               f"⚠️ NOT EXECUTED - {signal.get('market')} {signal.get('direction')}",
               f"{ctx_line(signal)}\n"
               f"Daily execution cap reached ({cap}/day). The signal is "
               "tracked as research only - no trade was placed.",
               meta={"telegram_important": True},
               signal_id=signal.get("id"))
        return

    try:
        entry, sl = float(signal["entry"]), float(signal["sl"])
        pip = PIP_SIZE.get(market)
        _tight, _min_pips = _stop_too_tight(entry, sl, pip, market)
        if _tight:
            store.update("signals", signal["id"], {
                "execution_status": "SKIPPED_STOP_TOO_TIGHT",
                "mt5_note": f"SL {abs(entry - sl) / pip:.1f} pips from entry - the broker's live "
                            f"minimum is {_min_pips:g} pips (signal kept as advisory)"})
            _log(f"Execution skipped - the broker's OWN current minimum stop "
                 f"distance ({_min_pips:g} pips) is wider than this stop "
                 f"({abs(entry - sl) / pip:.1f} pips); the order would bounce "
                 "(retcode 10016). Signal kept as advisory.", market, kind="EXEC_WARN")
            from ..notifications.fmt import ctx_line
            notify(user_id, "EXECUTION_SKIPPED",
                   f"⚠️ NOT EXECUTED - {signal.get('market')} {signal.get('direction')}",
                   f"{ctx_line(signal)}\n"
                   f"The broker's own current minimum stop distance "
                   f"({_min_pips:g} pips) is wider than this stop "
                   f"({abs(entry - sl) / pip:.1f} pips) - the order would bounce. "
                   "No trade was placed.",
                   signal_id=signal.get("id"))
            _emit(user_id, "ENTRY", "SKIPPED", market=market, signal=signal,
                  detail="broker stops-level would bounce this order")
            return
        # OWNER GOLD-PAIR GUIDE 2026-11-02 (section 5): per-strategy
        # account-level entry gates - spread cap, one-open-position, shared
        # daily soft stop. Data-driven (risk/strategy_rules.py); strategies
        # without a rule set are untouched.
        from ..risk import strategy_rules as _srr
        _sr = _srr.rules_for(signal.get("strategy_id"))
        if _sr:
            _gok, _gcode, _gwhy = _strategy_entry_gates(store, user_id,
                                                        signal, market, _sr)
            if not _gok:
                store.update("signals", signal["id"], {
                    "execution_status": f"SKIPPED_RISK_{_gcode}",
                    "mt5_note": f"{_gcode}: {_gwhy}"})
                _log(f"Execution skipped - {_gcode}: {_gwhy}.",
                     market, kind="EXEC_WARN")
                _emit(user_id, "ENTRY", "SKIPPED", market=market,
                      signal=signal, detail=f"{_gcode}: {_gwhy}")
                from ..notifications.fmt import ctx_line
                notify(user_id, "EXECUTION_SKIPPED",
                       f"⚠️ NOT EXECUTED - {market} {signal.get('direction')}",
                       f"{ctx_line(signal)}\n"
                       f"{_gcode}: {_gwhy} (strategy guide rules).",
                       signal_id=signal.get("id"))
                return

        # P10 deterministic pre-trade guards: news / spread / vol / correlation.
        # Every refusal is loud (status + ledger + log + notification).
        try:
            from ..risk_checks import check_entry
            ok, guard, gwhy = check_entry(user_id, market,
                                          direction=signal.get("direction"))
        except Exception as exc:
            # the guard chain itself must never fail-open (2026-09-29 lesson)
            ok, guard, gwhy = False, "GUARDS", (
                f"guard chain error ({type(exc).__name__}) - entry blocked (fail-closed)")
        if not ok:
            status_key = f"SKIPPED_RISK_{guard}"
            store.update("signals", signal["id"], {
                "execution_status": status_key,
                "mt5_note": f"{guard} guard: {gwhy}"})
            _log(f"Execution skipped - {guard} guard: {gwhy}. Signal kept as advisory.",
                 market, kind="EXEC_WARN")
            _emit(user_id, "ENTRY", "SKIPPED", market=market, signal=signal,
                  detail=f"{guard} guard: {gwhy}")
            from ..notifications.fmt import ctx_line
            notify(user_id, "EXECUTION_SKIPPED",
                   f"⚠️ NOT EXECUTED - {market} {signal.get('direction')}",
                   f"{ctx_line(signal)}\n"
                   f"Risk guard {guard}: {gwhy}. The signal is tracked as "
                   "research only - no trade was placed.",
                   signal_id=signal.get("id"))
            return
        risk_pct = min(float(((_goals_doc(user_id) or {}).get("risk_per_trade_pct", 1.0)) or 1.0),
                       settings.execution_risk_pct_cap)
        # TP level: static (1/2/3) or AUTO = probability-driven selection from
        # the trade's context bucket (user directive 2026-09-25: "the TP
        # manager should work with probability"). Auditable record lands on
        # the signal doc either way.
        # OWNER BRIEF 2026-10-24 (R:R audit): a strategy-defined target WINS.
        # Signals with a single intended TP (tp2/tp3 empty - both live spec
        # strategies) are sent with THAT target. The TP-level manager only
        # applies to signals that genuinely define multiple targets. This is
        # the exact spot where intended-1:3 setups went out at 1:1 in
        # September (orderRR 1.0 vs rr_primary 3.0, prod evidence).
        _tp2, _tp3 = signal.get("tp2"), signal.get("tp3")
        if _tp2 in (None, "", 0) and _tp3 in (None, "", 0):
            tp_level = fallback_level = 1     # the strategy's own target
        elif signal.get("strategy_id") in PINSTRIPE_TP2_STRATEGIES:
            # PINSTRIPE V6: TP1 is the ladder-managed partial (50% + BE);
            # the broker ticket carries TP2 = the final target (locked spec)
            tp_level = fallback_level = 2
        else:
            tp_level = fallback_level = 2
            raw = str(settings.execution_tp_level).strip().upper()
            if raw.isdigit() and int(raw) in (1, 2, 3):
                tp_level = fallback_level = int(raw)
            else:   # AUTO
                try:
                    from .tp_picker import pick_tp_level
                    sel = pick_tp_level(signal, min_sample=int(os.getenv("TP_PROB_MIN_SAMPLE", "20")),
                                        fallback_level=2)
                    tp_level = int(sel.get("level") or 2)
                    fallback_level = tp_level
                    store.update("signals", signal["id"], {"tp_selection": sel})
                    if sel.get("source") == "probability":
                        _log(f"TP level {tp_level} selected by probability "
                             f"(P(1R)={sel.get('p1')}, P(2R)={sel.get('p2')}, P(3R)={sel.get('p3')}, "
                             f"n={sel.get('n')}).", market, kind="EXEC")
                except Exception:
                    tp_level = 2
        tp = signal.get(f"tp{max(1, min(3, tp_level))}") or signal.get("tp1")

        if mode == "vps" and kind == "fanout":
            from .fanout import fanout_signal
            fanout_signal(signal, user_id, store, fanout_targets or [])
            return

        if mode == "vps":
            acct = bridge_get("/account")
            if not acct or "balance" not in acct:
                store.update("signals", signal["id"], {"execution_status": "SKIPPED_BRIDGE_OFFLINE"})
                _log("Execution skipped - VPS bridge offline (signal NOT sent to broker).",
                     market, kind="EXEC_WARN")
                _emit(user_id, "ENTRY", "SKIPPED", market=market, signal=signal,
                      detail="bridge offline")
                from ..notifications.fmt import ctx_line
                notify(user_id, "EXECUTION_SKIPPED",
                       f"⚠️ NOT EXECUTED - {signal.get('market')} {signal.get('direction')}",
                       f"{ctx_line(signal)}\n"
                       "VPS bridge offline - the order was NOT sent to the "
                       "broker. Signal kept as research only.",
                       meta={"telegram_important": True},
                       signal_id=signal.get("id"))
                return
            with _exec_lock:
                dup = _setup_already_sent(store, signal)
                if dup:
                    store.update("signals", signal["id"], {
                        "execution_status": "SKIPPED_SETUP_ALREADY_EXECUTED",
                        "mt5_note": f"same setup already sent via {dup}"})
                    _log("Execution skipped - this exact setup (same market, "
                         f"direction and candle) is already on the account via {dup}. "
                         "One broker order per setup.", market, kind="EXEC_WARN")
                    _emit(user_id, "ENTRY", "SKIPPED", market=market, signal=signal,
                          detail=f"duplicate setup (already via {dup})")
                    from ..notifications.fmt import ctx_line
                    notify(user_id, "EXECUTION_SKIPPED",
                           f"⚠️ NOT EXECUTED - {signal.get('market')} {signal.get('direction')}",
                           f"{ctx_line(signal)}\n"
                           "This exact setup is already on the account (one "
                           "broker order per setup). Research only - no "
                           "second trade was placed.",
                           signal_id=signal.get("id"))
                    return
                store.update("signals", signal["id"], {"execution_status": "EXECUTING"})
            # SPREAD-AWARE SIZING (owner brief 2026-10-28): the order
            # fills at the live ask (BUY) / bid (SELL), so risk is
            # measured from THAT price, not the signal price. Levels are
            # never moved - sizing adapts, and a spread-broken R:R is
            # refused below instead of "repaired".
            _quote = _live_quote(market)
            _fill_px = None
            if _quote:
                _is_buy = signal["direction"].upper() == "BUY"
                _fill_px = _quote["ask"] if _is_buy else _quote["bid"]
                _spread = _fill_px - _quote["bid"] if _is_buy else _quote["ask"] - _fill_px
                _log(f"Live quote {market}: bid {_quote['bid']} / ask {_quote['ask']} "
                     f"(spread {_spread:.5g}) - sizing + R:R measured from the "
                     f"{'ask' if _is_buy else 'bid'}.", market)
            # ANCHOR FIRST (postmortem SIG-20261029-030, owner directive):
            # the stop the trade will actually CARRY must drive the lot size.
            # Sizing against the signal's original SL while the fill has
            # drifted toward it invents a tiny stop and explodes the size
            # (17-pip drift on GBPUSD sized 4.25 lots against a 1.2-pip gap
            # and got capped into a $182 refusal). Anchor, stop and ladder
            # are computed HERE, before any sizing math.
            _anchor = _fill_px or entry
            _delta = _anchor - entry
            sl_eff = sl + _delta
            # OWNER TP POLICY (directive 2026-10-28): risk is $50 per trade,
            # so the target ladder is fixed in R, not in strategy structure
            # points: tp1 = +1R (+$50), tp2 = +2R (+$100), tp3 = +3R (+$150),
            # measured from the re-anchored entry and stop. The BROKER order
            # carries TP = tp3; the trade manager works the ladder in between
            # (tp1 partial, tp2 SL lock at +1R, AI reversal protection).
            # The strategy's structure still sets the STOP; only the targets
            # are universal now. Trail strategies keep the managed trail
            # (no broker TP) untouched.
            _trail_only = signal.get("strategy_id") in TRAIL_ONLY_STRATEGIES
            tp1_eff = tp2_eff = tp3_eff = None
            if not _trail_only:
                _sign = 1.0 if str(signal.get("direction", "")).upper() == "BUY" else -1.0
                _stop_d = abs(_anchor - sl_eff)
                tp1_eff = round(_anchor + _sign * _stop_d, 5)
                tp2_eff = round(_anchor + _sign * 2.0 * _stop_d, 5)
                tp3_eff = round(_anchor + _sign * 3.0 * _stop_d, 5)
                tp_eff = tp3_eff
            else:
                tp_eff = (tp + _delta) if tp else None
            # OWNER 2026-10-29: the user's DOLLAR risk wins when set (> 0);
            # otherwise fall back to the % of balance. $50 is the default.
            # Source of truth = the RISK SETTINGS doc (what the Settings UI
            # writes); the goals doc is the legacy fallback.
            _g = _goals_doc(user_id) or {}
            _risk_doc = (store.list("settings", filters={"userId": user_id,
                                                         "kind": "risk"}, limit=1) or [{}])[0]
            _risk_usd = float(_risk_doc.get("risk_per_trade_usd", 0.0) or 0.0) \
                or float(_g.get("risk_per_trade_usd", 50.0) or 0.0)
            # GOLD-PAIR GUIDE 2026-11-02 (section 5): a strategy that
            # declares its own risk overrides the account default BEFORE any
            # sizing, with the profit-protect halving (1.5% -> 0.75% once
            # equity >= start + 70% of the target). Everything downstream
            # (risk_pct, calc_lot, broker-truth resize, the 1.35x dollar
            # guard, the min-lot tier) flows from this number.
            if _sr.get("risk_usd") and str(signal.get("strategy_id") or "") in (
                    "strategy_r16_gold_choch_30m", "strategy_r15_noise_us100",
                    "strategy_r15_noise_btcusd", "strategy_r3_tsmom_h1_limit_v2",
                    "strategy_r3_rsi2_daily_v2", "strategy_dark_venus_fixed_h1_v2"):
                # NEW BOOK v2 (IMPLEMENTATION_GUIDE-2 section 3): equity-curve
                # sizing - risk_for_candidate decides $30 vs $7.50 from the
                # closed-trade curves (R3 shared actual, DV shadow). Applied
                # ONCE here and kept fixed for the submitted order.
                try:
                    from ..strategies.equity_sizing_v2 import risk_for_candidate as _rfc
                    _risk_usd = float(_rfc(str(signal["strategy_id"]), market,
                                           _closed_trades_for_sizing(store, user_id)))
                    try:
                        _eq_now = float((bridge_get("/account", timeout=8)
                                         or {}).get("equity") or 0.0)
                    except Exception:
                        _eq_now = 0.0
                    if _risk_usd >= 30.0 - 1e-9 and 0.0 < _eq_now < 5000.0:
                        _risk_usd = 25.0   # OWNER DIRECTIVE 2026-12-30 #5
                        _log(f"{market}: equity < $5,000 - base risk $25 until "
                             "balance recovers (directive #5).", market)
                    store.update("signals", signal["id"], {
                        "risk_usd_at_signal": round(_risk_usd, 2),
                        "size_multiplier": round(_risk_usd / 30.0, 4)})
                    _log(f"{market}: equity-curve sizing -> risk {_risk_usd:.2f} "
                         f"(guide section 3).", market)
                except Exception as _exc:
                    _risk_usd = float(_sr.get("risk_usd") or 30.0)
                    _log(f"{market}: sizing helper unavailable ({type(_exc).__name__}) "
                         f"- base risk {_risk_usd:.2f}.", market)
            elif _sr.get("risk_usd"):
                # FINAL BOOK (guide 2026-11-17, sections 4.2 + 5): the
                # owner's BALANCED preset base ($87.50 phase 1) x the
                # strategy weight (the signal carries risk_weight: 1.0 core
                # legs, 0.5 FXFADE/UJ-LTC) x the guide's x1.5 boost once
                # profit >= $120 - replacing the old halving. The open-risk
                # gate's room (section 4.3, stashed on the signal) caps it.
                _risk_usd = float(_sr["risk_usd"]) * float(
                    signal.get("risk_weight") or _sr.get("risk_weight") or 1.0)
                try:
                    _accts = store.list("trading_accounts",
                                        filters={"userId": user_id,
                                                 "is_active": True}, limit=1)
                    _pr = (_accts[0].get("prop_rules") or {}) if _accts else {}
                    _start = float(_pr.get("account_start_balance") or 0)
                    _boost_at = float(_sr.get("boost_after_profit_usd") or 0)
                    _boost_mult = float(_sr.get("boost_mult") or 1.0)
                    _equity = float(acct.get("equity") or 0.0)
                    if (_boost_at > 0 and _start > 0 and _boost_mult > 1.0
                            and _equity >= _start + _boost_at):
                        _risk_usd *= _boost_mult
                        _log(f"{market}: profit >= {_boost_at:.2f} - guide "
                             f"boost x{_boost_mult:g} -> risk {_risk_usd:.2f}.",
                             market)
                except Exception:
                    pass   # boost is an optimization, never a blocker
                _room = signal.get("risk_room_usd")
                if _room is not None and float(_room) < _risk_usd:
                    _risk_usd = max(float(_room), 0.0)
                    _log(f"{market}: open-risk gate capped risk at "
                         f"{_risk_usd:.2f} (guide section 4.3).", market)
            _bal = float(acct.get("balance") or 0.0)
            if _risk_usd > 0 and _bal > 0:
                risk_pct = (_risk_usd / _bal) * 100.0
            lots = calc_lot(market, _anchor, sl_eff, _bal, risk_pct)
            # OWNER 2026-10-29: the user-selected DOLLAR amount IS the risk.
            # The legacy low/medium/high lot-mode multiplier only applies on
            # the % fallback (no dollar setting) - it must never silently
            # override the dollar number the user typed.
            _mode = "medium"          # neutral: the dollar path IS the setting
            if not (_risk_usd > 0):
                _mode = _lot_mode(user_id)
                lots = apply_lot_mode(lots, _mode)
            # BROKER-TRUTH RESIZE (postmortem 2026-10-30): correct the lot
            # by the ratio of broker-vs-table pip values so the user's
            # DOLLAR risk is exact on THIS broker even if the static table
            # drifts. Ratio (not recompute) so lot-mode multipliers survive.
            _target_usd = _risk_usd if _risk_usd > 0 else _bal * risk_pct / 100.0
            _true_risk_per_lot = _risk_usd_of(market, _anchor, sl_eff, 1.0)
            if _target_usd > 0 and (_true_risk_per_lot is None or _true_risk_per_lot <= 0):
                if market not in PIP_SIZE:
                    _reject_pretrade(store, signal, user_id, market,
                                     "SYMBOL_UNSUPPORTED",
                                     f"{market} is not a supported/configured "
                                     "instrument - refusing to fall back to "
                                     "any other symbol")
                else:
                    _reject_pretrade(store, signal, user_id, market,
                                     "CONTRACT_TRUTH_UNAVAILABLE",
                                     f"broker contract values for {market} are "
                                     "unavailable - refusing to size on a static "
                                     "table (postmortem 2026-10-30)")
                return
            _table_risk_per_lot = (abs(_anchor - sl_eff)
                                   / PIP_SIZE.get(market, 1.0)) \
                * PIP_VALUE.get(market, 10.0)
            if _true_risk_per_lot and _table_risk_per_lot > 0:
                # broker charges MORE per pip than the table thinks -> FEWER
                # lots: scale by table/truth (0.27 x 185/1855 = 0.03 on the
                # NAS100 postmortem numbers)
                _ratio = _table_risk_per_lot / _true_risk_per_lot
                if abs(_ratio - 1.0) > 0.05:
                    _log(f"Broker-truth resize {market}: pip value "
                         f"{PIP_VALUE.get(market, 10.0):.2f} -> "
                         f"{_pip_value_usd(market):.2f}/pip; lot {lots} -> "
                         f"{round(lots * _ratio, 2):.2f}.", market, kind="EXEC_WARN")
                    lots = max(0.01, round(lots * _ratio / LOT_STEP) * LOT_STEP)
                    lots = round(lots, 2)
            # OWNER RULE 2026-11-02 - minimum-lot tier:
            #   required_lot < 0.01 and 0.01-lot risk <= cap -> TAKE at 0.01
            #   required_lot < 0.01 and 0.01-lot risk >  cap -> REFUSE
            #   required_lot >= 0.01                         -> normal 1.35x rule
            _lots_required = (_target_usd / _true_risk_per_lot) \
                if (_true_risk_per_lot and _target_usd > 0) else None
            _min_lot_tier = False
            if _lots_required is not None and _lots_required < LOT_STEP:
                _min_risk = _risk_usd_of(market, _anchor, sl_eff, LOT_STEP)
                if _min_risk is not None and _min_risk <= MIN_LOT_RISK_CAP_USD:
                    _log(f"{market}: stop too wide to size ${_target_usd:.0f} "
                         f"(needs {_lots_required:.3f} lots); min lot 0.01 "
                         f"risks ${_min_risk:.2f} <= ${MIN_LOT_RISK_CAP_USD:.0f} "
                         "cap - taking the broker minimum (owner 2026-11-02).",
                         market, kind="EXEC_WARN")
                    lots = LOT_STEP
                    _min_lot_tier = True
                elif _min_risk is not None:
                    _reject_pretrade(store, signal, user_id, market,
                                     "RISK_USD_MISMATCH",
                                     f"stop too wide for the ${_target_usd:.0f} "
                                     f"setting: minimum lot 0.01 would risk "
                                     f"${_min_risk:.2f} > the "
                                     f"${MIN_LOT_RISK_CAP_USD:.0f} cap - refusing")
                    return
            if lots > MAX_LOTS:
                _log(f"Lot size capped {lots} -> {MAX_LOTS} (EXECUTION_MAX_LOTS).", market,
                     kind="EXEC_WARN")
                lots = MAX_LOTS
            # DOLLAR-RISK GUARD (postmortem 2026-10-30): the FINAL order,
            # measured at broker truth, must be within 35% of the user's
            # dollar risk setting - else refuse loudly. This is the seatbelt
            # that would have blocked the $482 NAS100 order that breached
            # the $50-risk account.
            _final_usd = _risk_usd_of(market, _anchor, sl_eff, lots)
            if (_target_usd > 0 and not _min_lot_tier and _final_usd is not None
                    and _final_usd > _target_usd * 1.35):
                _why = (f"RISK_USD_MISMATCH: order risks ${_final_usd:.2f} "
                        f"({lots:.2f} lots) but the user's risk setting is "
                        f"${_target_usd:.2f} - refusing the oversize order")
                _reject_pretrade(store, signal, user_id, market,
                                 "RISK_USD_MISMATCH", _why)
                return
            if lots <= 0:
                _reject_pretrade(store, signal, user_id, market,
                                 "LOTS_INVALID", "lot sized to zero at broker truth")
                return
            # PROP-FIRM BUDGET CAP (owner brief 2026-10-10, s.6): shrink-only
            # cap from the account's CONFIGURED challenge rules (an account
            # without prop_rules is not governed and passes straight through).
            # Never enlarges; refuses the entry when no risk budget remains.
            try:
                from ..risk.propfirm import cap_lots as _pf_cap
                from ..engine.daily import daily_state as _daily_state
                _acct_doc = None
                try:
                    from ..api.routes_accounts import active_account as _aa
                    _acct_doc = _aa(user_id)
                except Exception:
                    _acct_doc = None
                if _acct_doc:
                    _pip = PIP_SIZE.get(market, 0.1)
                    _pipv = PIP_VALUE.get(market, 10.0)
                    _stop_usd_per_lot = (abs(_anchor - sl_eff) / _pip) * _pipv
                    _d = _daily_state(user_id)
                    _pf = _pf_cap(_acct_doc, {
                        "daily_pl": float(_d.get("total_usd") or 0.0),
                        "consecutive_losses": int(_d.get("consecutive_losses") or 0),
                        "peak_equity": _acct_doc.get("peak_equity"),
                    }, lots, _stop_usd_per_lot)
                    if not _pf.get("allowed"):
                        store.update("signals", signal["id"], {
                            "execution_status": "SKIPPED_PROP_FIRM_BUDGET",
                            "mt5_note": str(_pf.get("reason"))[:200]})
                        _log(f"Execution skipped - prop-firm budget: "
                             f"{_pf.get('reason')}", market, kind="EXEC_WARN")
                        _emit(user_id, "ENTRY", "SKIPPED", market=market,
                              signal=signal, detail=str(_pf.get("reason"))[:120])
                        return
                    if _pf.get("shrunk"):
                        _log(f"Prop-firm cap: lot {lots} -> {_pf['lots']} "
                             f"(challenge {_pf.get('budgets', {}).get('label')}).",
                             market, kind="EXEC_WARN")
                        lots = float(_pf["lots"])
            except Exception as _pf_exc:
                _log(f"Prop-firm cap check failed ({type(_pf_exc).__name__}) - "
                     "continuing with the standard risk math.", market,
                     kind="EXEC_WARN")
            _tp_dist = abs(float(tp1_eff) - float(_anchor)) if tp1_eff else None
            lots, _stopped = _challenge_gate(
                store, user_id, signal, market, lots, abs(_anchor - sl_eff), _tp_dist)
            if _stopped:
                return
            if _delta:
                _log(f"Re-anchored {market} {signal['direction']} to the live "
                     f"{'ask' if signal['direction'].upper() == 'BUY' else 'bid'} {_anchor} "
                     f"(signal entry {entry}): SL {sl}->{sl_eff}; ladder re-anchored "
                     f"1R/2R/3R = {tp1_eff}/{tp2_eff}/{tp3_eff}.", market)
            if tp1_eff is not None:
                store.update("signals", signal["id"], {
                    "order_entry": _anchor,
                    "strategy_tp1": signal.get("tp1"), "strategy_tp2": signal.get("tp2"),
                    "strategy_tp3": signal.get("tp3"),
                    "tp1": tp1_eff, "tp2": tp2_eff, "tp3": tp3_eff,
                    "mt5_note": (("entered at live "
                                  f"{'ask' if signal['direction'].upper() == 'BUY' else 'bid'} "
                                  f"{_anchor} (signal entry {entry}); " if _delta else "")
                                 + f"owner TP ladder: tp1 1R +$50, tp2 2R +$100, "
                                   f"tp3 3R +$150; order TP at tp3")[:250]})
            # UNIVERSAL PRE-TRADE VALIDATION (owner brief 2026-10-24, s.3,
            # amended 2026-10-28: market movement is re-anchored above, never
            # refused): the composed order must match the strategy's own rules
            # exactly - direction, sides, configured R:R, sizing. Refuse
            # genuinely broken orders, never repair their structure.
            store.update("signals", signal["id"],
                         {"order_rr": _planned_rr(_anchor, sl_eff, tp_eff), "order_tp": tp_eff})
            _ok, _code, _why = validate_order(
                market=market, direction=signal.get("direction"),
                entry=_anchor, sl=sl_eff, tp=tp_eff, lots=lots,
                intended_rr=signal.get("rr_primary"),
                declared_tps=([tp1_eff, tp2_eff, tp3_eff] if tp1_eff is not None
                              else [signal.get("tp1"), signal.get("tp2"), signal.get("tp3")]),
                symbol_known=market in PIP_SIZE,
                strategy_status=(store.list("strategies", filters={"id": signal.get("strategy_id")}, limit=1) or [{}])[0].get("status"),
                lifecycle=_life, pip_size=PIP_SIZE.get(market),
                pip_value=PIP_VALUE.get(market), min_stop_pips=None,
                balance=float(acct.get("balance") or 0.0),
                eff_risk_pct=risk_pct * LOT_MODE_MULT.get(_mode, 1.0),
                lots_cap=MAX_LOTS, dup_checked=True, budgets_allowed=True,
                allow_no_tp=signal.get("strategy_id") in TRAIL_ONLY_STRATEGIES,
                reference_price=None,   # drift is re-anchored, never refused (owner 2026-10-28)
                budget_cap_usd=(MIN_LOT_RISK_CAP_USD if _min_lot_tier else None))
            if not _ok:
                _reject_pretrade(store, signal, user_id, market, _code, _why)
                return
            from .order_ledger import LedgerError, claim as claim_order
            order_detail = (f"{signal['direction']} {lots} lots @ {_anchor}, "
                            f"SL {sl_eff}, TP {tp_eff}")
            try:
                claimed = claim_order(store, user_id, signal, account_id, detail=order_detail)
            except LedgerError as exc:
                store.update("signals", signal["id"], {
                    "execution_status": "FAILED_LEDGER",
                    "mt5_note": "Order ledger could not be written - order not sent"})
                _emit(user_id, "ENTRY", "SKIPPED", market=market, signal=signal,
                      detail=f"ledger write failed ({exc})")
                return
            ledger_row = claimed["row"]
            idem_key = claimed["key"]
            signal["_idempotency_key"] = idem_key
            if claimed["action"] == "exists":
                stage = ledger_row.get("stage")
                already = (store.get("signals", signal["id"]) or {}).get("execution_status")
                if stage in ("CONFIRMED", "SENT") or ledger_row.get("ticket"):
                    if already == "SUBMITTED":
                        return
                    if ledger_row.get("ticket"):
                        _apply_fill(store, signal, {
                            "ok": True, "ticket": ledger_row.get("ticket"),
                            "volume": ledger_row.get("volume"),
                            "price": ledger_row.get("price"),
                            "duplicate": True}, lots)
                    else:
                        store.update("signals", signal["id"], {
                            "execution_status": "SKIPPED_ALREADY_SENT",
                            "mt5_note": "This signal was already sent"})
                    return
                if stage == "FAILED":
                    store.update("signals", signal["id"], {
                        "execution_status": "FAILED",
                        "mt5_note": "Broker already rejected this order - not sent again"})
                    return
                found, checked = broker_already_filled(signal.get("signal_id"), MAGIC)
                if found:
                    _apply_fill(store, signal, found, lots)
                    return
                if not checked:
                    store.update("signals", signal["id"], {
                        "execution_status": "UNKNOWN",
                        "mt5_note": "A previous attempt exists and the terminal could not be read"})
                    _emit(user_id, "ENTRY", "UNKNOWN", market=market, signal=signal,
                          detail="prior claim; terminal could not be re-read",
                          idempotency_key=idem_key)
                    return
            _t0 = time.time()
            res = submit_order({
                "signal_id": signal["signal_id"], "symbol": market,
                "direction": signal["direction"], "lots": lots,
                "sl": sl_eff, "tp": tp_eff, "magic": MAGIC},
                signal.get("signal_id"), MAGIC)
            _lat = (time.time() - _t0) * 1000.0
            if res and res.get("ok"):
                _apply_fill(store, signal, res, lots)
                _log(f"MT5 EXECUTED {market} {signal['direction']} {res.get('volume')} lots "
                     f"@ {res.get('price')} (ticket {res.get('ticket')})."
                     + (f" Risk level: {_mode}." if _mode != "medium" else ""), market)
            elif res and res.get("unknown"):
                err = res.get("error") or res.get("detail") or "terminal state unknown"
                store.update("signals", signal["id"],
                             {"execution_status": "UNKNOWN", "mt5_error": str(err)[:200]})
                _log(f"Execution UNKNOWN on bridge - {err}", market, kind="EXEC_WARN")
                _emit(user_id, "ENTRY", "UNKNOWN", market=market, signal=signal,
                      detail=str(err), latency_ms=_lat, idempotency_key=idem_key)
            else:
                err = (res or {}).get("error") or (res or {}).get("detail") or \
                      f"HTTP {(res or {}).get('http_status')}"
                store.update("signals", signal["id"],
                             {"execution_status": "FAILED", "mt5_error": str(err)[:200]})
                _log(f"Execution FAILED on bridge - {err}", market, kind="EXEC_WARN")
                _emit(user_id, "ENTRY", "FAILED", market=market, signal=signal,
                      detail=str(err), latency_ms=_lat, idempotency_key=idem_key)

        else:   # manual: queue for the PC connector
            if not connector_online(user_id) and not _connector_seen(user_id):
                store.update("signals", signal["id"], {"execution_status": "SKIPPED_PC_NEVER_CONNECTED"})
                _log("Execution skipped - no MT5 PC has ever connected (pair it in Settings).",
                     market, kind="EXEC_WARN")
                return
            bal = (float(((_goals_doc(user_id) or {}).get("mt5_account") or {}).get("balance") or 0)
                   or float(((_goals_doc(user_id) or {}).get("account_balance")) or 0))
            if bal <= 0:
                store.update("signals", signal["id"], {"execution_status": "SKIPPED_NO_BALANCE"})
                _log("Execution skipped - no MT5 account balance known yet (connect the PC once).",
                     market, kind="EXEC_WARN")
                return
            lots = calc_lot(market, entry, sl, bal, risk_pct)
            _mode = _lot_mode(user_id)
            lots = apply_lot_mode(lots, _mode)
            if lots > MAX_LOTS:
                _log(f"Lot size capped {lots} -> {MAX_LOTS} (EXECUTION_MAX_LOTS).", market,
                     kind="EXEC_WARN")
                lots = MAX_LOTS
            # PROP-FIRM BUDGET CAP (owner brief 2026-10-10, s.6): shrink-only
            # cap from the account's CONFIGURED challenge rules (an account
            # without prop_rules is not governed and passes straight through).
            # Never enlarges; refuses the entry when no risk budget remains.
            try:
                from ..risk.propfirm import cap_lots as _pf_cap
                from ..engine.daily import daily_state as _daily_state
                _acct_doc = None
                try:
                    from ..api.routes_accounts import active_account as _aa
                    _acct_doc = _aa(user_id)
                except Exception:
                    _acct_doc = None
                if _acct_doc:
                    _pip = PIP_SIZE.get(market, 0.1)
                    _pipv = PIP_VALUE.get(market, 10.0)
                    _stop_usd_per_lot = (abs(entry - sl) / _pip) * _pipv
                    _d = _daily_state(user_id)
                    _pf = _pf_cap(_acct_doc, {
                        "daily_pl": float(_d.get("total_usd") or 0.0),
                        "consecutive_losses": int(_d.get("consecutive_losses") or 0),
                        "peak_equity": _acct_doc.get("peak_equity"),
                    }, lots, _stop_usd_per_lot)
                    if not _pf.get("allowed"):
                        store.update("signals", signal["id"], {
                            "execution_status": "SKIPPED_PROP_FIRM_BUDGET",
                            "mt5_note": str(_pf.get("reason"))[:200]})
                        _log(f"Execution skipped - prop-firm budget: "
                             f"{_pf.get('reason')}", market, kind="EXEC_WARN")
                        _emit(user_id, "ENTRY", "SKIPPED", market=market,
                              signal=signal, detail=str(_pf.get("reason"))[:120])
                        return
                    if _pf.get("shrunk"):
                        _log(f"Prop-firm cap: lot {lots} -> {_pf['lots']} "
                             f"(challenge {_pf.get('budgets', {}).get('label')}).",
                             market, kind="EXEC_WARN")
                        lots = float(_pf["lots"])
            except Exception as _pf_exc:
                _log(f"Prop-firm cap check failed ({type(_pf_exc).__name__}) - "
                     "continuing with the standard risk math.", market,
                     kind="EXEC_WARN")
            _tp_dist = abs(float(tp) - float(entry)) if tp else None
            lots, _stopped = _challenge_gate(
                store, user_id, signal, market, lots, abs(entry - sl), _tp_dist)
            if _stopped:
                return
            # UNIVERSAL PRE-TRADE VALIDATION (static checks at queue time;
            # the live entry-drift guard does not apply here - there is no
            # authoritative cloud-side price while the connector is offline;
            # the queue carries the signal's own levels untouched).
            # Refuse, never repair. (Dup protection: single authorized trader,
            # the connector acks each signal_id once - unchanged semantics.)
            _ref = None
            if signal.get("id"):
                store.update("signals", signal["id"],
                             {"order_rr": _planned_rr(entry, sl, tp), "order_tp": tp})
            _ok, _code, _why = validate_order(
                market=market, direction=signal.get("direction"),
                entry=entry, sl=sl, tp=tp, lots=lots,
                intended_rr=signal.get("rr_primary"),
                declared_tps=[signal.get("tp1"), signal.get("tp2"), signal.get("tp3")],
                symbol_known=market in PIP_SIZE,
                strategy_status=(store.list("strategies", filters={"id": signal.get("strategy_id")}, limit=1) or [{}])[0].get("status"),
                lifecycle=_life, pip_size=PIP_SIZE.get(market),
                pip_value=PIP_VALUE.get(market), min_stop_pips=None,
                balance=float(bal or 0.0),
                eff_risk_pct=risk_pct * LOT_MODE_MULT.get(_mode, 1.0),
                lots_cap=MAX_LOTS, dup_checked=True, budgets_allowed=True,
                allow_no_tp=signal.get("strategy_id") in TRAIL_ONLY_STRATEGIES,
                reference_price=_ref)
            if not _ok:
                _reject_pretrade(store, signal, user_id, market, _code, _why)
                return
            cmd = store.create("exec_commands", {
                "userId": user_id, "signal_doc_id": signal["id"],
                "signal_id": signal["signal_id"], "status": "PENDING",
                "payload": {"signal_id": signal["signal_id"], "symbol": market,
                            "direction": signal["direction"], "lots": lots,
                            "sl": sl, "tp": tp, "magic": MAGIC},
                "createdAt": datetime.now(timezone.utc).isoformat()})
            store.update("signals", signal["id"],
                         {"execution_status": "QUEUED_PC", "mt5_command_id": cmd["id"],
                          "mt5_volume": lots})
            _log(f"Order queued for your MT5 PC ({market} {signal['direction']} {lots} lots).",
                 market)
    except Exception as exc:
        if os.getenv("FXM_DEBUG"):
            import traceback
            traceback.print_exc()
        try:
            store.update("signals", signal["id"], {"execution_status": "FAILED",
                                                   "mt5_error": type(exc).__name__[:200]})
        except Exception:
            pass
        # 3.0 spec: EVERY failure is loud - ledger + Telegram, never silent.
        try:
            _emit(user_id, "ENTRY", "FAILED", market=signal.get("market"),
                  signal=signal,
                  detail=f"{type(exc).__name__}: {str(exc)[:120]}")
            from ..notifications.fmt import ctx_line
            notify(user_id, "EXECUTION_FAILED",
                   f"❌ ENTRY FAILED - {signal.get('market')} {signal.get('direction')}",
                   f"{ctx_line(signal)}\n"
                   f"Error: {type(exc).__name__}: {str(exc)[:140]}\n"
                   "No trade was opened - the failure is recorded in the "
                   "Execution ledger.",
                   signal_id=signal.get("id"))
        except Exception:
            pass
        _log(f"Execution error - {type(exc).__name__}", market, kind="EXEC_WARN")


def _apply_fill(store, signal: dict, res: dict, lots: float) -> None:
    """Record the broker fill WITH the R:R truth (owner brief 2026-10-24):
    intended_rr = the strategy's configured multiple; executed_rr = the same
    levels measured from the ACTUAL fill; entry_slippage = fill - entry."""
    _int_rr = _exec_rr = _slip = None
    try:
        # the R:R truth follows the ORDER: the ticket TP (order_tp - equals
        # tp1 for single-target strategies, TP2 for the PINSTRIPE pair),
        # falling back to tp1; rr_primary was validated against that level
        _tp_raw = signal.get("order_tp") or signal.get("tp1")
        _tp = float(_tp_raw) if _tp_raw not in (None, "", 0) else None
        e, sl = float(signal["entry"]), float(signal["sl"])
        fill = res.get("price")
        if _tp is not None and abs(e - sl) > 0:
            _int_rr = round(abs(_tp - e) / abs(e - sl), 4)
        if fill and float(fill) > 0 and abs(float(fill) - sl) > 0:
            if _tp is not None:
                _exec_rr = round(abs(_tp - float(fill)) / abs(float(fill) - sl), 4)
            _slip = round(float(fill) - e, 5)
    except Exception:
        pass
    store.update("signals", signal["id"], {
        "execution_status": "SUBMITTED", "mt5_ticket": res.get("ticket"),
        "managed": bool(signal.get("managed_market")),
        "mt5_position_id": res.get("position_id"), "mt5_volume": res.get("volume") or lots,
        "mt5_open_price": res.get("price"),
        "mt5_symbol": res.get("symbol"),   # broker-resolved name (suffix/alias included)
        "intended_rr": _int_rr, "executed_rr": _exec_rr, "entry_slippage": _slip,
        "mt5_executed_at": datetime.now(timezone.utc).isoformat()})

    # Owner directive 2026-10-28: a filled trade is NEVER auto-closed for
    # slippage. The fill is recorded with its honest executed_rr; the live
    # SL/TP on the ticket (re-anchored at submission) manage the trade.

    # OWNER DIRECTIVE (2026-10-25): the "trade entered" Telegram message -
    # fired ONLY here, on a real broker fill (never on signal creation).
    try:
        _e = float(res.get("price") or signal.get("entry") or 0)
        _sl = float(signal.get("sl") or 0)
        _tp_raw = signal.get("order_tp") or signal.get("tp1")
        _tp = float(_tp_raw) if _tp_raw not in (None, "", 0) else None
        _dir = str(signal.get("direction") or "")
        _name = (signal.get("strategy_name") or signal.get("strategy_id") or "")
        _sid = signal.get("signal_id") or signal.get("id") or ""
        # the owner's Trading Signal card (mockup 2026-11-22): exact layout,
        # fill price as the honest entry, honest no-TP line, live balance
        from ..notifications.cards import balance_for, signal_card
        _owner = signal.get("userId") or settings.owner_user_id
        _title, _body = signal_card(signal, fill_px=_e,
                                    balance=balance_for(_owner))
        notify(_owner, "TRADE_ENTERED", _title, _body,
               signal_id=signal.get("id"))
    except Exception:
        pass

    _emit(signal.get("userId") or settings.owner_user_id, "ENTRY", "CONFIRMED",
          market=signal.get("market"), signal=signal,
          ticket=res.get("ticket"),
          detail=f"broker ticket {res.get('ticket')} @ {res.get('price')}")


# ---------------------------------------------------------------------------
# position management primitives (Phase 3 - the AI trade manager drives these)
# ---------------------------------------------------------------------------
def modify_sl(user_id: str, ticket: int, new_sl: float, reason: str = "") -> dict:
    """Move the SL of an open position. vps: immediate bridge call.
    manual: queued for the PC connector (15-min TTL like entries).
    off: refused. Never raises; the caller decides what to do with the result."""
    if exec_hard_off():
        return {"ok": False, "error": "execution disabled by env (signals-only)"}
    mode = user_mode(user_id)
    store = get_store()
    try:
        if mode == "off":
            _log("SL change skipped - execution is off.", kind="EXEC_WARN")
            return {"ok": False, "error": "execution off"}
        note = f" ({reason})" if reason else ""
        if mode == "vps":
            _emit(user_id, "MODIFY_SL", "REQUESTED", ticket=ticket,
                  detail=f"SL -> {new_sl}{note}")
            _t0 = time.time()
            res = bridge_post("/modify_sl",
                              {"ticket": int(ticket), "sl": float(new_sl)}) or {}
            _lat = (time.time() - _t0) * 1000.0
            if res.get("ok"):
                _log(f"MT5 SL moved to {new_sl} on #{ticket}{note}.", kind="EXEC")
                _emit(user_id, "MODIFY_SL", "CONFIRMED", ticket=ticket,
                      detail=f"SL -> {new_sl}", latency_ms=_lat)
            else:
                err = res.get("error") or res.get("detail") or res.get("http_status")
                _log(f"MT5 SL change FAILED on #{ticket} - {err}{note}", kind="EXEC_WARN")
                _emit(user_id, "MODIFY_SL", "FAILED", ticket=ticket,
                      detail=str(err), latency_ms=_lat)
            return res
        _emit(user_id, "MODIFY_SL", "QUEUED", ticket=ticket,
              detail=f"SL -> {new_sl}{note} (PC connector)")
        cmd = store.create("exec_commands", {
            "userId": user_id, "type": "modify_sl", "status": "PENDING",
            "payload": {"type": "modify_sl", "ticket": int(ticket),
                        "sl": float(new_sl), "reason": reason[:120]},
            "createdAt": datetime.now(timezone.utc).isoformat()})
        _log(f"SL change queued for your MT5 PC (#{ticket} -> {new_sl}){note}.", kind="EXEC")
        return {"ok": True, "queued": True, "command_id": cmd["id"]}
    except Exception as exc:
        _log(f"SL change error - {type(exc).__name__}", kind="EXEC_WARN")
        return {"ok": False, "error": type(exc).__name__}


def partial_close_position(user_id: str, ticket: int, volume: float = None,
                           fraction: float = None, reason: str = "") -> dict:
    """Close part of an open position (volume in lots, or fraction 0<f<1).
    Same transports as modify_sl. Never raises."""
    if exec_hard_off():
        return {"ok": False, "error": "execution disabled by env (signals-only)"}
    mode = user_mode(user_id)
    store = get_store()
    try:
        if mode == "off":
            _log("Partial close skipped - execution is off.", kind="EXEC_WARN")
            return {"ok": False, "error": "execution off"}
        payload = {"ticket": int(ticket)}
        if volume is not None:
            payload["volume"] = float(volume)
        if fraction is not None:
            payload["fraction"] = float(fraction)
        note = f" ({reason})" if reason else ""
        if mode == "vps":
            _emit(user_id, "PARTIAL_CLOSE", "REQUESTED", ticket=ticket,
                  detail=f"partial {volume or fraction}{note}")
            _t0 = time.time()
            res = bridge_post("/partial_close", payload) or {}
            _lat = (time.time() - _t0) * 1000.0
            if res.get("ok"):
                _log(f"MT5 partial close #{ticket}: closed {res.get('closed_volume')} "
                     f"lots, {res.get('remaining_volume')} left{note}.", kind="EXEC")
                _emit(user_id, "PARTIAL_CLOSE", "CONFIRMED", ticket=ticket,
                      detail=f"closed {res.get('closed_volume')}, left "
                             f"{res.get('remaining_volume')}", latency_ms=_lat)
            else:
                err = res.get("error") or res.get("detail") or res.get("http_status")
                _log(f"MT5 partial close FAILED on #{ticket} - {err}{note}", kind="EXEC_WARN")
                _emit(user_id, "PARTIAL_CLOSE", "FAILED", ticket=ticket,
                      detail=str(err), latency_ms=_lat)
            return res
        _emit(user_id, "PARTIAL_CLOSE", "QUEUED", ticket=ticket,
              detail=f"partial {volume or fraction}{note} (PC connector)")
        cmd = store.create("exec_commands", {
            "userId": user_id, "type": "partial_close", "status": "PENDING",
            "payload": {"type": "partial_close", **payload, "reason": reason[:120]},
            "createdAt": datetime.now(timezone.utc).isoformat()})
        _log(f"Partial close queued for your MT5 PC (#{ticket}){note}.", kind="EXEC")
        return {"ok": True, "queued": True, "command_id": cmd["id"]}
    except Exception as exc:
        _log(f"Partial close error - {type(exc).__name__}", kind="EXEC_WARN")
        return {"ok": False, "error": type(exc).__name__}


# ---------------------------------------------------------------------------
# daily-wall helpers (SS22 cancel pendings / SS27 optional close-all)
# ---------------------------------------------------------------------------
def cancel_pending_entries(user_id: str, reason: str) -> int:
    """Withdraw still-pending automatic ENTRY orders (SS22). Management
    commands (modify_sl / partial_close / close_all) are never touched."""
    store = get_store()
    n = 0
    for c in store.list("exec_commands", filters={"userId": user_id,
                                                  "status": "PENDING"}, limit=20):
        ctype = (c.get("type") or "execute").lower()
        if ctype != "execute":
            continue
        store.update("exec_commands", c["id"], {
            "status": "CANCELLED_DAILY_WALL", "cancel_reason": str(reason)[:120],
            "cancelledAt": datetime.now(timezone.utc).isoformat()})
        sig = store.get("signals", c.get("signal_doc_id") or "")
        if sig and sig.get("userId") == user_id:
            store.update("signals", sig["id"], {
                "execution_status": "CANCELLED_DAILY_WALL"})
        n += 1
    if n:
        _log(f"{n} pending entr{'y' if n == 1 else 'ies'} withdrawn "
             f"({reason}) - no duplicate orders.", kind="EXEC_WARN")
    return n


def _challenge_gate(store, user_id: str, signal: dict, market: str,
                    lots: float, sl_distance: float, tp_distance=None):
    """Additional challenge gate. Returns (lots, stopped).

    Not governed: lots unchanged, stopped False. Governed and refused, or
    the gate itself failing: stopped True and the order is not sent.
    A governed pass may only shrink the lot.
    """
    try:
        from ..risk.runtime import apply_entry_cap
        verdict = apply_entry_cap(user_id, market, lots, sl_distance, tp_distance)
    except Exception as exc:
        verdict = {"governed": True, "allowed": False, "code": "RISK_ENGINE",
                   "reason": f"challenge gate failed ({type(exc).__name__}) - entry blocked"}
    if not verdict.get("governed"):
        return lots, False
    if not verdict.get("allowed"):
        why = f"{verdict.get('code')}: {verdict.get('reason')}"
        if signal.get("id"):
            store.update("signals", signal["id"], {
                "execution_status": f"SKIPPED_RISK_{verdict.get('code') or 'CHALLENGE'}",
                "mt5_note": why[:200]})
        _log(f"Execution skipped - challenge gate: {why}", market, kind="EXEC_WARN")
        _emit(user_id, "ENTRY", "SKIPPED", market=market, signal=signal, detail=why[:160])
        return lots, True
    new_lots = verdict.get("lots")
    try:
        new_lots = float(new_lots)
    except (TypeError, ValueError):
        new_lots = lots
    if new_lots < float(lots) - 1e-9:
        _log(f"Challenge cap: lot {lots} -> {new_lots}.", market, kind="EXEC_WARN")
        return new_lots, False
    return lots, False


def _enforce_on_loss_limit(user_id: str, st: dict) -> None:
    if exec_hard_off():
        return
    """SS27 Option B (opt-in): close open positions when the daily LOSS limit
    is hit. Default is Option A (stop entries only). Runs once per day."""
    store = get_store()
    if not st.get("hit_loss"):
        return
    goals = _goals_doc(user_id) or {}
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    if goals.get("on_loss_close_done_day") == today:
        return
    risk_doc = store.list("settings", filters={"userId": user_id, "kind": "risk"}, limit=1)
    risk = risk_doc[0] if risk_doc else {}
    from ..engine.daily import on_loss_limit_mode
    if on_loss_limit_mode(risk) != "stop_and_close":
        return
    _goals_update(user_id, {"on_loss_close_done_day": today})   # once, even on failure
    mode = user_mode(user_id)
    closed = 0
    if mode == "vps":
        pos = bridge_get("/positions", timeout=8) or {}
        for p in (pos.get("positions") or []):
            if int(p.get("magic") or 0) != MAGIC:
                continue
            res = bridge_post("/close", {"ticket": p.get("ticket")}) or {}
            if res.get("ok"):
                closed += 1
            else:
                _log(f"Loss-limit close FAILED on #{p.get('ticket')} - "
                     f"{res.get('error') or res.get('detail')}", kind="EXEC_WARN")
    elif mode == "manual":
        if connector_online(user_id):
            store.create("exec_commands", {
                "userId": user_id, "type": "close_all", "status": "PENDING",
                "payload": {"type": "close_all", "reason": "daily loss limit"},
                "createdAt": datetime.now(timezone.utc).isoformat()})
            _log("Close-all queued for your MT5 PC (daily loss limit protection).",
                 kind="EXEC_WARN")
            closed = -1   # queued, not confirmed
        else:
            _log("Loss limit: close-all NOT possible - PC connector offline.",
                 kind="EXEC_WARN")
    if closed > 0:
        _log(f"Loss-limit protection closed {closed} position(s).", kind="EXEC_WARN")


def close_position(user_id: str, ticket: int, reason: str = "") -> dict:
    """Close a full open position (AI EXIT + loss-limit protection path).
    Same transports as modify_sl. Never raises."""
    if exec_hard_off():
        return {"ok": False, "error": "execution disabled by env (signals-only)"}
    mode = user_mode(user_id)
    store = get_store()
    try:
        if mode == "off":
            _log("Close skipped - execution is off.", kind="EXEC_WARN")
            return {"ok": False, "error": "execution off"}
        note = f" ({reason})" if reason else ""
        if mode == "vps":
            _emit(user_id, "CLOSE_FULL", "REQUESTED", ticket=ticket, detail=f"close{note}")
            _t0 = time.time()
            res = bridge_post("/close", {"ticket": int(ticket)}) or {}
            _lat = (time.time() - _t0) * 1000.0
            if res.get("ok"):
                _log(f"MT5 position #{ticket} closed{note}.", kind="EXEC")
                _emit(user_id, "CLOSE_FULL", "CONFIRMED", ticket=ticket,
                      detail="position closed", latency_ms=_lat)
            else:
                err = res.get("error") or res.get("detail") or res.get("http_status")
                _log(f"MT5 close FAILED on #{ticket} - {err}{note}", kind="EXEC_WARN")
                _emit(user_id, "CLOSE_FULL", "FAILED", ticket=ticket,
                      detail=str(err), latency_ms=_lat)
            return res
        _emit(user_id, "CLOSE_FULL", "QUEUED", ticket=ticket,
              detail=f"close{note} (PC connector)")
        cmd = store.create("exec_commands", {
            "userId": user_id, "type": "close_full", "status": "PENDING",
            "payload": {"type": "close_full", "ticket": int(ticket),
                        "reason": reason[:120]},
            "createdAt": datetime.now(timezone.utc).isoformat()})
        _log(f"Close queued for your MT5 PC (#{ticket}){note}.", kind="EXEC")
        return {"ok": True, "queued": True, "command_id": cmd["id"]}
    except Exception as exc:
        _log(f"Close error - {type(exc).__name__}", kind="EXEC_WARN")
        return {"ok": False, "error": type(exc).__name__}


# ---------------------------------------------------------------------------
# connector command lifecycle (manual mode)
# ---------------------------------------------------------------------------
def pull_commands(user_id: str) -> List[dict]:
    """Hand the connector its pending orders (oldest first) and mark them SENT."""
    store = get_store()
    docs = store.list("exec_commands", filters={"userId": user_id, "status": "PENDING"}, limit=5)
    now = datetime.now(timezone.utc).isoformat()
    out = []
    for c in docs:
        store.update("exec_commands", c["id"], {"status": "SENT", "sentAt": now})
        out.append({"command_id": c["id"], **(c.get("payload") or {})})
    return out


def ack_command(user_id: str, command_id: str, ok: bool, res: dict) -> Optional[dict]:
    store = get_store()
    cmd = store.get("exec_commands", command_id)
    if not cmd or cmd.get("userId") != user_id:
        return None
    store.update("exec_commands", command_id, {
        "status": "DONE" if ok else "FAILED",
        "result": {k: res.get(k) for k in ("ticket", "position_id", "volume", "price", "error")},
        "ackedAt": datetime.now(timezone.utc).isoformat()})
    sig = store.get("signals", cmd.get("signal_doc_id") or "")
    if sig and sig.get("userId") == user_id:
        if ok:
            _apply_fill(store, sig, res, (cmd.get("payload") or {}).get("lots", 0))
            _log(f"MT5 PC EXECUTED {sig.get('market')} {sig.get('direction')} "
                 f"{res.get('volume')} lots @ {res.get('price')} (ticket {res.get('ticket')}).",
                 sig.get("market"))
        else:
            store.update("signals", sig["id"], {"execution_status": "FAILED",
                                                "mt5_error": str(res.get("error"))[:200]})
            _log(f"MT5 PC order FAILED - {res.get('error')}", sig.get("market"), kind="EXEC_WARN")
            _emit(user_id, "ENTRY", "FAILED", market=sig.get("market"), signal=sig,
                  detail=f"PC connector: {res.get('error')}")
    return cmd


def expire_stale_commands() -> int:
    """Honest expiry: orders queued while the PC was away are marked expired."""
    store = get_store()
    cutoff = (datetime.now(timezone.utc).timestamp() - COMMAND_TTL_S) * 1
    n = 0
    for c in store.list("exec_commands", filters={"status": "PENDING"}, limit=50):
        try:
            ts = datetime.fromisoformat(str(c.get("createdAt", "")).replace("Z", "+00:00")).timestamp()
        except Exception:
            continue
        if ts < cutoff:
            store.update("exec_commands", c["id"], {"status": "EXPIRED_OFFLINE"})
            sig = store.get("signals", c.get("signal_doc_id") or "")
            if sig and sig.get("userId") == c.get("userId"):
                store.update("signals", sig["id"], {"execution_status": "EXPIRED_PC_OFFLINE"})
            _emit(c.get("userId"), "ENTRY", "EXPIRED",
                  market=(sig or {}).get("market"),
                  signal={"signal_id": c.get("signal_id"), "id": c.get("signal_doc_id")},
                  detail="PC offline - command TTL expired")
            n += 1
    return n


# ---------------------------------------------------------------------------
# real W/L confirmation from MT5 deal history (shared by both transports)
# ---------------------------------------------------------------------------
# position_ids already confirmed and written back - skipped before ANY store
# read so the 48h deal window never re-processes the same trades all day
# (Firestore free-tier quota: the re-reads alone burned ~50k reads/day and
# latched the whole app into quota mode).
_CONFIRMED_POSITIONS: set = set()


def apply_deals(user_id: str, deals: List[dict]) -> int:
    """Confirm closed trades from broker deals (entry deal comment = signal_id)."""
    store = get_store()
    positions: Dict[Any, Dict[str, Any]] = {}
    for d in deals or []:
        if int(d.get("magic") or 0) != MAGIC:
            continue
        pos = positions.setdefault(d.get("position_id"), {"entry": None, "exits": []})
        if d.get("entry") == 0:
            pos["entry"] = d
        else:
            pos["exits"].append(d)

    updated = 0
    for pos_id, p in positions.items():
        if not p["exits"] or not p["entry"]:
            continue
        if pos_id in _CONFIRMED_POSITIONS:
            continue
        sig_id = (p["entry"].get("comment") or "").strip()
        if not sig_id:
            continue
        # PARTIAL-EXIT GUARD (PINSTRIPE ladders, 2026-10-25): a TP1 partial
        # (e.g. 50%) also writes an exit deal. Confirming on it would close
        # the signal early, report a half-trade P/L as the final result and
        # permanently skip the REAL close (position_id would be marked
        # confirmed). A trade is complete only when the exit volume covers
        # the entry volume (5% tolerance for volume rounding).
        entry_vol = float(p["entry"].get("volume") or 0)
        exit_vol = sum(float(e.get("volume") or 0) for e in p["exits"])
        if entry_vol > 0 and exit_vol + 1e-9 < 0.95 * entry_vol:
            continue                         # wait for the remaining exits
        docs = store.list("signals", filters={"userId": user_id, "signal_id": sig_id}, limit=1)
        if not docs or docs[0].get("mt5_confirmed"):
            continue
        # entry deal carries (part of) the commission - it must count in P/L
        pl = round(sum(float(e.get("profit") or 0) + float(e.get("commission") or 0)
                       + float(e.get("swap") or 0) for e in [p["entry"]] + p["exits"]), 2)
        vol = sum(float(e.get("volume") or 0) for e in p["exits"])
        store.update("signals", docs[0]["id"], {
            "completed": True, "status": "CLOSED_MT5",
            "outcome": "WIN" if pl > 0 else ("LOSS" if pl < 0 else "BREAK_EVEN"),
            "mt5_confirmed": True, "mt5_pl": pl,
            "mt5_close_price": p["exits"][-1].get("price"),
            "mt5_closed_at": datetime.now(timezone.utc).isoformat()})
        updated += 1
        _CONFIRMED_POSITIONS.add(pos_id)
        # the owner's Trade Update card (mockup 2026-11-22): TP HIT / SL HIT
        # by where the trade closed, broker-confirmed dollars, live balance
        from ..notifications.cards import balance_for, trade_update_card
        from ..notifications.service import notify
        _sdoc = docs[0]
        _title, _body = trade_update_card(
            _sdoc, close_px=(p["exits"][-1].get("price")
                             or _sdoc.get("mt5_close_price")), pl=pl,
            balance=balance_for(user_id, store=store))
        notify(user_id, "TRADE_COMPLETED", _title, _body,
               signal_id=_sdoc["id"],
               meta={"mt5_pl": pl, "position_id": pos_id},
               store=store)
    return updated


def sync_deals(user_id: str) -> int:
    """VPS mode: pull deals since the last sync from the bridge.

    BUGFIX (2026-09-19): the first sweep used to start 'now - 7 days', so if
    that one sweep failed (e.g. during a quota latch) and a later sweep
    advanced the cursor, the skipped trades were NEVER confirmed. Now the
    first successful sweep backfills the WHOLE history (since=0) and only
    then sets mt5_backfill_done; failures leave the flag unset so the next
    run retries the full window. apply_deals is idempotent (skips already-
    confirmed docs).

    BUGFIX (2026-09-24): an incremental 5-minute window can contain a
    position's EXIT deal but not its ENTRY deal (opened hours earlier) -
    apply_deals needs the entry deal (it carries the signal_id comment) so
    the close was silently skipped and the app showed ghost "ACTIVE"
    signals for trades the broker had already closed. The window now always
    overlaps MT5_DEAL_LOOKBACK_S (default 48h); idempotency makes the
    overlap free."""
    if user_mode(user_id) != "vps" or not settings.bridge_url:
        return 0
    goals = _goals_doc(user_id) or {}
    since = int(goals.get("mt5_deal_sync_ts") or 0)
    if not goals.get("mt5_backfill_done"):
        since = 0
    lookback = int(os.getenv("MT5_DEAL_LOOKBACK_S", str(48 * 3600)))
    since = max(0, since - max(0, lookback))
    data = bridge_get(f"/deals?since={since}", timeout=20)
    if not data:
        return 0
    n = apply_deals(user_id, data.get("deals") or [])
    _goals_update(user_id, {"mt5_deal_sync_ts": int(time.time()),
                            "mt5_backfill_done": True})
    return n


def connector_push_deals(user_id: str, deals: List[dict]) -> int:
    """Manual mode: the connector pushes fresh deals."""
    n = apply_deals(user_id, deals or [])
    _goals_update(user_id, {"mt5_deal_sync_ts": int(time.time())})
    return n


# ---------------------------------------------------------------------------
# honest status for Settings
# ---------------------------------------------------------------------------
def _max_trades_per_day(user_id: str) -> int:
    """Effective execution daily cap: the user's settings doc first (kind=risk,
    key max_trades_per_day), env fallback. Read through THIS module's store
    binding so tests/instrumented stores stay consistent."""
    try:
        docs = get_store().list("settings", filters={"userId": user_id, "kind": "risk"},
                                limit=1)
        v = int(docs[0].get("max_trades_per_day") or 0) if docs else 0
        if v > 0:
            return v
    except Exception:
        pass
    return settings.execution_max_trades_per_day


def status(user_id: str) -> dict:
    goals = _goals_doc(user_id) or {}
    mode = user_mode(user_id)
    # configured TP level for display (env: "AUTO" | "1" | "2" | "3")
    tp_level = str(settings.execution_tp_level or "2").strip().upper()
    acct = goals.get("mt5_account")
    bridge_acct = bridge_get("/account") if mode == "vps" else None
    if bridge_acct:
        acct = bridge_acct
    return {
        "mode": mode,
        "enabled": execution_enabled(user_id),
        "bridge": {
            "configured": bool(settings.bridge_url),
            "online": bool(bridge_acct and "balance" in bridge_acct),
            "account": bridge_acct,
            "note": None if settings.bridge_url else "MT5_BRIDGE_URL not set - finish the VPS setup first.",
        },
        "pairing_code": ensure_pairing_code(user_id) if mode == "manual" else (goals.get("mt5_pairing_code")),
        "connector_online": connector_online(user_id),
        "connector_last_seen": goals.get("mt5_connector_seen"),
        "connector_machine": goals.get("mt5_connector_machine"),
        "account": acct,
        "trades_today": _executed_today(user_id) if mode != "off" else 0,
        "max_per_day": _max_trades_per_day(user_id),
        "risk_cap_pct": settings.execution_risk_pct_cap,
        "tp_level": tp_level,
        "last_deal_sync": goals.get("mt5_deal_sync_ts"),
        "note": {
            "off": "Execution off - signals are advisory only.",
            "manual": "Your MT5 PC executes queued orders via the ForexMind connector.",
            "vps": "Demo-account execution via your VPS bridge. Real fills, real W/L.",
        }[mode],
    }
