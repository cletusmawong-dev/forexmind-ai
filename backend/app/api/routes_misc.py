"""Notifications, settings/goals, system info routes (SPEC §14, §30, §35-§37, §45)."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query

from ..agent import core as agent_core
from ..agent.ai_provider import ai_status
from ..config import INITIAL_MARKETS, settings
from ..models.schemas import GoalSettings, RiskSettings
from ..state import State
from .deps import get_user_id

router = APIRouter(tags=["misc"])


# ---------------------------------------------------------------- notifications
@router.get("/notifications")
def notifications(user_id: str = Depends(get_user_id), limit: int = Query(50, le=200)):
    items = State.store.list("notifications", filters={"userId": user_id}, limit=limit)
    unread = sum(1 for n in items if not n.get("read"))
    return {"notifications": items, "unread": unread}


@router.post("/notifications/read")
def mark_read(body: dict, user_id: str = Depends(get_user_id)):
    store = State.store
    ids = body.get("ids")
    for n in store.list("notifications", filters={"userId": user_id, "read": False}, limit=300):
        if ids is None or n["id"] in ids:
            store.update("notifications", n["id"], {"read": True})
    return {"ok": True}


# ---------------------------------------------------------------- goals & risk
@router.get("/goals")
def get_goals(user_id: str = Depends(get_user_id)):
    return agent_core.get_goals(user_id)


@router.patch("/goals")
def patch_goals(body: GoalSettings, user_id: str = Depends(get_user_id)):
    return agent_core.patch_goals(user_id, body.model_dump(exclude_none=True))


@router.get("/settings")
def get_settings(user_id: str = Depends(get_user_id)):
    risk = agent_core.get_risk(user_id)
    # the honest toggle universe for the UI: only markets the server actually
    # scans (NAS100 listed too - it is accepted but inert unless MARKETS_EXTRA)
    from ..config import MARKET_CATALOG, MARKET_CATALOG_ALL
    risk["available_markets"] = sorted(
        set(INITIAL_MARKETS) | {"NAS100"} | set(MARKET_CATALOG_ALL))
    risk["market_catalog"] = [{"group": g, "markets": ms}
                              for g, ms in MARKET_CATALOG.items()]
    return risk


@router.patch("/settings")
def patch_settings(body: RiskSettings, user_id: str = Depends(get_user_id)):
    try:
        return agent_core.patch_risk(user_id, body.model_dump(exclude_none=True))
    except ValueError as exc:
        # owner validation errors are client errors, not server crashes
        raise HTTPException(status_code=422, detail=str(exc))


# ---------------------------------------------------------------- system info
@router.get("/daily")
def daily_status(user_id: str = Depends(get_user_id)):
    """Account-level daily picture: target/limit walls, P/L, entry state."""
    from ..engine.daily import daily_state
    return daily_state(user_id)


@router.get("/calendar")
def calendar():
    """Upcoming high-impact economic events (next 48h) + honest feed status."""
    from ..market_data.calendar import high_impact, feed_status
    evs = high_impact(hours=48)
    return {"events": [{"title": e["title"], "country": e["country"],
                        "impact": e["impact"], "time": e["time"]} for e in evs[:12]],
            "feed": feed_status()}


@router.get("/candles")
def candles_storage(user_id: str = Depends(get_user_id)):
    """Candle storage stats (real recorded history per market)."""
    from ..market_data import candle_store
    return candle_store.stats()


@router.get("/candles/{market}")
def candles_history(market: str, user_id: str = Depends(get_user_id),
                    limit: int = Query(300, le=600)):
    """Stored 15M candle history (oldest -> newest)."""
    from ..market_data import candle_store
    m = market.upper()
    if m not in candle_store.MARKETS:
        raise HTTPException(status_code=404, detail=f"Unknown market {m}")
    return {"market": m, "tf": candle_store.TF,
            "candles": candle_store.history(m, limit=limit)}


@router.get("/system/status")
def system_status(user_id: str = Depends(get_user_id)):
    """VPS-readiness health view (user spec §15).

    Every section separates CONFIGURED from CONNECTED. Nothing reports
    'connected' merely because configuration exists.
    """
    from ..config import settings
    from ..market_data.candle_store import stats as candle_stats
    from ..market_data.integrity import detect_gaps
    import pandas as pd
    from datetime import datetime, timezone

    provider = State.provider
    cap = dict(getattr(provider, "capabilities", {}))
    candles_info = candle_stats()
    now = int(datetime.now(timezone.utc).timestamp())
    markets = {}
    for m, info in (candles_info.get("markets") or {}).items():
        last = None
        if info.get("last"):
            try:
                last = int(pd.Timestamp(info["last"].replace(" ", "T") + "Z").timestamp())
            except Exception:
                last = None
        stale = None if last is None else (now - last > 4 * 3600)
        markets[m] = {"candles": info.get("count", 0),
                      "last_candle": info.get("last"),
                      "stale": stale}

    stream_configured = bool(settings.market_data_stream_url)
    bridge_configured = bool(settings.bridge_url)
    from ..execution.mt5 import bridge_get, status as exec_status
    # Broker account data is PRIVATE to the owner (multi-user, 2026-10-01):
    # other accounts are signals-only and never see the master MT5 account.
    owner = user_id == settings.owner_user_id
    acct = bridge_get("/account") if (bridge_configured and owner) else None
    try:
        execution = exec_status(user_id)
    except Exception:
        execution = {"mode": "off"}

    return {
        "market_data": {
            "provider": provider.name,
            "demo": provider.is_demo,
            "source": (provider.data_source() if hasattr(provider, "data_source") else "provider"),
            "capabilities": cap,
            "stream": {"configured": stream_configured,
                       "connected": False,  # no stream provider exists today
                       "note": None if stream_configured else
                               "MARKET_DATA_STREAM_URL not set - no tick stream (honest default)."},
            "candle_storage": {"tf": candles_info.get("tf"),
                               "total": candles_info.get("total"),
                               "persist_errors": candles_info.get("persist_errors")},
            "markets": markets,
            "configured": True,
            "connected": not provider.is_demo,
        },
        "vps_bridge": {
            "configured": bridge_configured,
            "reachable": bool(acct and isinstance(acct, dict) and "balance" in acct),
            "note": None if bridge_configured else
                    "MT5_BRIDGE_URL not set - VPS not configured yet.",
            "broker_note": (None if acct is not None else
                            ("Signals-only account - the broker connection is private to the owner"
                             if bridge_configured else None)) if not owner else None,
        },
        "execution": {
            "mode": (execution or {}).get("mode", "off"),
            "kill_switch": not ((execution or {}).get("enabled", False)),
            "daily_cap": settings.execution_max_trades_per_day,
            "risk_cap_pct": settings.execution_risk_pct_cap,
            "tp_level": settings.execution_tp_level,
        },
        "principle": "Configured != connected. Execution stays OFF unless the user enables it.",
    }


@router.get("/execution/status")
def execution_status(user_id: str = Depends(get_user_id)):
    """Honest MT5 execution status (bridge, account, kill switch, counters)."""
    from ..execution.mt5 import status
    return status(user_id)


@router.get("/execution/accounts")
def execution_accounts(user_id: str = Depends(get_user_id)):
    """LILFISH + PROP package account runtimes (config, engines, floors)."""
    from ..execution.accounts import enabled_runtimes, get_runtimes, self_check_status
    try:
        runtimes = get_runtimes()
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"account runtime error: {exc}")
    out = {"self_check": self_check_status(), "accounts": {}}
    for name, rt in runtimes.items():
        floor = None
        try:
            floor = (round(float(rt.engine.current_floor), 2)
                     if rt.kind == "lilfish" else round(float(rt.engine.current_floors()[0]), 2))
        except Exception:
            pass
        out["accounts"][name] = {
            "enabled": rt.enabled, "mode": rt.mode, "kind": rt.kind,
            "firm": rt.acct.get("firm"), "broker": rt.acct.get("broker"),
            "strategy_ids": rt.active_strategy_ids(),
            "provisioned": bool(rt.resolve_broker_account()),
            "floor": floor,
            "open_trades": len(rt.tm.trades),
        }
    return out


@router.post("/execution/selfcheck")
def execution_selfcheck(user_id: str = Depends(get_user_id)):
    """Re-run the package launch self-check on demand (live gate evidence)."""
    if user_id != settings.owner_user_id:
        raise HTTPException(status_code=403, detail="owner only")
    from ..execution.accounts import run_self_check
    rep = run_self_check(force=True)
    return {"ok": rep.get("ok"), "errors": rep.get("errors"),
            "warnings": rep.get("warnings")}


@router.get("/execution/heartbeat")
def execution_heartbeat(user_id: str = Depends(get_user_id)):
    """60s per-account heartbeat (bridge, terminal, Algo Trading, login guard,
    feed freshness, self-check) - the monitoring table without alerts."""
    from ..execution.accounts import enabled_runtimes
    return {"accounts": [rt.heartbeat() for rt in enabled_runtimes()]}


_BRIDGE_GET_PATHS = {"/health", "/account", "/orders", "/positions"}
_BRIDGE_POST_PATHS = {"/login"}


@router.post("/execution/bridge_admin")
def execution_bridge_admin(body: dict, user_id: str = Depends(get_user_id)):
    """OWNER-ONLY remote relay to an account's OWN bridge (no SSH needed).

    body: {"account": "LILFISH", "path": "/login" | "/health" | ...,
           "payload": {...}?} - path whitelist, payload never logged."""
    if user_id != settings.owner_user_id:
        raise HTTPException(403, "owner only")
    from ..execution.accounts import get_runtimes
    name = str(body.get("account") or "")
    rt = get_runtimes().get(name)
    if rt is None:
        raise HTTPException(404, f"unknown account {name}")
    path = str(body.get("path") or "/health")
    payload = body.get("payload") or {}
    if body.get("method", "POST") == "GET" or path in _BRIDGE_GET_PATHS:
        return {"account": name, "path": path, "resp": rt.bget(path, timeout=20)}
    if path not in _BRIDGE_POST_PATHS:
        raise HTTPException(422, "path not allowed (whitelist)")
    return {"account": name, "path": path, "resp": rt.bpost(path, payload, timeout=45)}


@router.post("/execution/set_mode")
def execution_set_mode(body: dict, user_id: str = Depends(get_user_id)):
    """OWNER-ONLY emergency switch: live <-> record_only, instant + restart-safe."""
    if user_id != settings.owner_user_id:
        raise HTTPException(403, "owner only")
    from ..execution.accounts import set_account_mode, get_runtimes
    name = str(body.get("account") or "")
    mode = str(body.get("mode") or "")
    try:
        out = set_account_mode(name, mode)
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    except KeyError as exc:
        raise HTTPException(404, str(exc))
    out["all_modes"] = {n: r.mode for n, r in get_runtimes().items()
                        if r.enabled}
    return out


@router.post("/execution/preflight")
def execution_preflight(user_id: str = Depends(get_user_id)):
    """SYMBOL + ORDER PRE-FLIGHT (owner brief item 3, NO order is sent).

    For every enabled account x every traded symbol: broker name/suffix,
    Market-Watch visibility, trade mode, volume min/step/max, stops/freeze
    level, filling mask, contract size, live tick recency - plus
    mt5.order_check() dry runs for a BUY and a SELL at the engine's current
    tier size. retcode 0 everywhere = the account is order-clean."""
    if user_id != settings.owner_user_id:
        raise HTTPException(status_code=403, detail="owner only")
    from ..execution.accounts import enabled_runtimes, run_self_check
    from ..risk.lot_sizing import calculate_lots
    run_self_check()   # cached; refreshes the gate evidence
    out = []
    for rt in enabled_runtimes():
        acct_report: Dict[str, Any] = {
            "account": rt.name, "kind": rt.kind, "mode": rt.mode,
            "expected_login": rt.expected_login or None,
            "terminal_login": None, "symbols": {}, "order_check": {}}
        snap = rt.account_snapshot()
        acct_report["terminal_login"] = (snap or {}).get("login")
        acct_report["login_ok"] = (snap or {}).get("login") == rt.expected_login \
            if rt.expected_login else None
        acct_report["equity"] = (snap or {}).get("equity")
        # the risk the engine would use right now (tier / phase sizing)
        equity = float((snap or {}).get("equity") or 0)
        if rt.kind == "lilfish" and equity > 0:
            try:
                tier_risk, _max_open = rt.engine.current_tier(equity)
            except Exception:
                tier_risk = 0.0
        else:
            tier_risk = float((rt.acct.get("risk_config") or {})
                              .get("min_day_risk_usd", 55.0) or 55.0)
        acct_report["tier_risk_usd"] = round(tier_risk, 2)
        for m in rt.markets:
            sym_rep: Dict[str, Any] = {}
            try:
                info = rt.bget(f"/symbol_info?market={m}", timeout=10) or {}
                sym_rep.update({
                    "broker_symbol": info.get("symbol"),
                    "visible": info.get("visible"),
                    "trade_mode": info.get("trade_mode_name") or info.get("trade_mode"),
                    "digits": info.get("digits"),
                    "volume_min": info.get("volume_min"),
                    "volume_step": info.get("volume_step"),
                    "volume_max": info.get("volume_max"),
                    "stops_level_price": info.get("stops_level_price"),
                    "freeze_level_price": info.get("freeze_level_price"),
                    "filling_mask": info.get("filling_mask"),
                    "contract_size": info.get("trade_contract_size"),
                    "tick": f"{info.get('trade_tick_size')}/{info.get('trade_tick_value')}",
                })
            except Exception as exc:
                sym_rep["error"] = f"symbol_info failed: {type(exc).__name__}"
            try:
                q = rt.bget(f"/quote?market={m}", timeout=10) or {}
                bid, ask = float(q.get("bid") or 0), float(q.get("ask") or 0)
                qt = int(q.get("time") or 0)
                age = (int(datetime.now(timezone.utc).timestamp()) - qt) if qt else None
                sym_rep["tick_age_s"] = age
                sym_rep["spread"] = round(ask - bid, 8) if bid and ask else None
                px = ask if ask else (bid or 0)
                # representative stop: max(stops_level x1.15, 0.5% of price)
                stl = float((sym_rep.get("stops_level_price") or 0) * 1.15)
                dist = max(stl, px * 0.005) if px else 0.0
                # engine-size lots at that risk
                try:
                    spec = rt.spec_for(m)
                    lr = calculate_lots(risk_usd=max(tier_risk, 1.0), entry_price=px,
                                        stop_price=px - dist, direction="BUY",
                                        spec=spec)
                    lots = float(lr.lots or 0)
                except Exception:
                    lots = 0.01
                acct_report["order_check"][m] = {}
                for d in ("BUY", "SELL"):
                    payload = {"market": m, "direction": d, "lots": lots,
                               "sl": (px - dist) if d == "BUY" else (px + dist),
                               "comment": f"preflight_{m}_{d}"}
                    try:
                        chk = rt.bpost("/order_check", payload, timeout=15) or {}
                        acct_report["order_check"][m][d] = {
                            "lots": lots, "retcode": chk.get("retcode"),
                            "ok": chk.get("ok"), "comment": chk.get("comment")}
                    except Exception as exc:
                        acct_report["order_check"][m][d] = {
                            "lots": lots, "ok": False,
                            "comment": f"order_check failed: {type(exc).__name__}"}
            except Exception as exc:
                sym_rep["quote_error"] = str(type(exc).__name__)
            acct_report["symbols"][m] = sym_rep
        out.append(acct_report)
    return {"accounts": out,
            "note": "order_check is a DRY RUN (mt5.order_check) - no order was sent"}


@router.post("/execution/mode")
def execution_mode(body: dict, user_id: str = Depends(get_user_id)):
    """Choose how orders are placed: off | manual (your MT5 PC) | vps bridge."""
    from ..execution.mt5 import set_mode, user_mode
    try:
        set_mode(user_id, str(body.get("mode", "off")))
    except PermissionError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"mode": user_mode(user_id)}


def _connector_user(x_pairing: Optional[str] = None) -> str:
    from ..execution.mt5 import user_for_pairing
    uid = user_for_pairing(x_pairing or "")
    if not uid:
        raise HTTPException(status_code=401, detail="unknown pairing code")
    return uid


@router.post("/execution/connector/hello")
def connector_hello(body: dict, x_pairing: Optional[str] = Header(None)):
    """Connector announces itself (PC on, MT5 running)."""
    from ..execution.mt5 import _touch_connector
    uid = _connector_user(x_pairing)
    _touch_connector(uid, machine=body.get("machine"), account=body.get("account"))
    return {"ok": True, "poll_seconds": 20}


@router.get("/execution/connector/pull")
def connector_pull(x_pairing: Optional[str] = Header(None)):
    """Connector heartbeat + pick up queued orders."""
    from ..execution.mt5 import _touch_connector, pull_commands
    uid = _connector_user(x_pairing)
    _touch_connector(uid)
    return {"commands": pull_commands(uid)}


@router.post("/execution/connector/ack")
def connector_ack(body: dict, x_pairing: Optional[str] = Header(None)):
    """Connector reports an order result."""
    from ..execution.mt5 import ack_command
    uid = _connector_user(x_pairing)
    cmd = ack_command(uid, str(body.get("command_id") or ""), bool(body.get("ok")), body)
    if cmd is None:
        raise HTTPException(status_code=404, detail="unknown command")
    return {"ok": True}


@router.post("/execution/connector/deals")
def connector_deals(body: dict, x_pairing: Optional[str] = Header(None)):
    """Connector pushes fresh MT5 deal history for real W/L confirmation."""
    from ..execution.mt5 import connector_push_deals
    uid = _connector_user(x_pairing)
    return {"confirmed": connector_push_deals(uid, body.get("deals") or [])}


@router.post("/execution/toggle")
def execution_toggle(body: dict, user_id: str = Depends(get_user_id)):
    """Kill switch: enable/disable auto-execution for this account."""
    from ..execution.mt5 import set_execution_enabled, execution_enabled
    enabled = bool(body.get("enabled"))
    set_execution_enabled(user_id, enabled)
    return {"enabled": execution_enabled(user_id)}


@router.get("/agent/brief")
def morning_brief(user_id: str = Depends(get_user_id)):
    """Today's AI morning brief (built once, cached per day)."""
    from ..agent import brief as brief_mod
    return {"brief": brief_mod.build(user_id), "date": brief_mod.today_key()}


@router.get("/system/info")
def system_info():
    return {
        "app": settings.app_name,
        "version": "0.1.0",
        "market_data": {
            "provider": State.provider.name,
            "demo": State.provider.is_demo,
            "source": (State.provider.data_source() if hasattr(State.provider, "data_source") else "provider"),
            "note": ("DEMO / HISTORICAL data - replayed stored datasets. Never presented "
                     "as live prices. Plug a real provider via the MarketDataProvider "
                     "interface.") if State.provider.is_demo else "Live provider connected.",
        },
        "ai": ai_status(),
        "database": {
            "store": type(State.store).__name__,
            "firestore_active": type(State.store).__name__ == "FirestoreStore",
            "note": "Set FIREBASE_PROJECT_ID (+ credentials) to activate live Firestore.",
            "init_error": getattr(__import__("app.db.store", fromlist=["store_init_error"]), "store_init_error", None),
        },
        "notifications": {"fcm": settings.fcm_enabled,
                          "telegram": {"configured": bool(settings.telegram_bot_token),
                                       "bot_username": settings.telegram_bot_username}},
        "markets": INITIAL_MARKETS,
        "disclaimer": ("ForexMind AI is a research & signal agent. It never executes "
                       "trades and never guarantees profits."),
    }
