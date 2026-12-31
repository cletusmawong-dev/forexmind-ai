"""ForexMind AI - FastAPI application.

The agent work loop (SPEC §15) runs here as a replay task:
GOAL -> OBSERVE -> ANALYZE -> CHECK STRATEGIES -> VALIDATE -> GENERATE SIGNAL
-> NOTIFY -> (user enters manually) -> TRACK OUTCOME -> ANALYZE -> LEARN.
"""
from __future__ import annotations

import asyncio
import contextlib
import time

import pandas as pd
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from .agent import core as agent_core
from .learning.auto_loop import run_research_cycle
from .config import INITIAL_MARKETS, settings
from .seed import seed_if_empty
from .db.store import get_store
from .state import State, init_state
from .api import (routes_agent, routes_aimanager, routes_auth, routes_journal, routes_learning,
                  routes_markets, routes_misc, routes_signals, routes_strategies,
                  routes_evidence, routes_research,
                  routes_trades, routes_telegram, routes_accounts,
           routes_intelligence, routes_admin, routes_evidence,
           routes_research, routes_charts, routes_insight, routes_news,
           routes_community, routes_home, routes_risk)

app = FastAPI(title="ForexMind AI", version="0.1.0",
              description="AI trading research & signal agent - signals only, never execution.")

app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"],
                   allow_headers=["*"])

for r in (routes_auth, routes_markets, routes_signals, routes_trades, routes_agent,
          routes_learning, routes_strategies, routes_journal, routes_misc, routes_telegram, routes_accounts,
          routes_intelligence, routes_aimanager, routes_admin, routes_evidence,
          routes_research, routes_charts, routes_insight, routes_news,           routes_community,
          routes_home, routes_risk):
    app.include_router(r.router, prefix=settings.api_prefix)


_scan_counter = 0
_current_task = "Initializing"
_last_loop_tick = 0.0          # scheduler heartbeat (health endpoint)


@app.on_event("startup")
async def startup():
    try:
        from .keep_warm import start as keep_warm_start
        keep_warm_start()
    except Exception:
        pass
    init_state()
    try:
        from .seed import ensure_strategy_docs
        ensure_strategy_docs()   # strategy registry only - never demo users/signals
        from .accounts.backfill import backfill_slot1
        backfill_slot1()          # no-op until the bridge is configured and the table exists
    except Exception as e:
        # Quota gate or transient DB issue: boot anyway so market-data and
        # health endpoints stay up; DB-backed features degrade honestly.
        print(f"[startup] database init degraded: {e}")
    # LILFISH + PROP PACKAGE (owner 2026-12-31): load account profiles, build
    # the per-account risk engines, run the launch self-check (0 errors gates
    # order routing; accounts start record_only regardless).
    try:
        from .execution.accounts import startup as accounts_startup
        _acct_boot = await asyncio.to_thread(accounts_startup)
        print(f"[startup] account runtime: {_acct_boot['accounts']} "
              f"self_check_ok={(_acct_boot.get('self_check') or {}).get('ok')}", flush=True)
    except Exception as e:
        print(f"[startup] account runtime degraded (fail-closed): "
              f"{type(e).__name__}: {e}", flush=True)
    if settings.jwt_secret_is_ephemeral:
        print("[startup] WARNING: FOREXMIND_JWT_SECRET is not set - using a random "
              "per-process secret (logins reset on every restart).", flush=True)
    from .execution.mt5 import exec_hard_off as _eho
    print("[startup] execution: " + ("OFF (signals only)" if _eho() else
          "ARMED via MT5 bridge (EXECUTION_MODE=mt5_bridge, kill switch off)"), flush=True)
    if not State.provider.is_demo:
        asyncio.create_task(live_loop())
        asyncio.create_task(warm_cache())
        _start_scheduler_watchdog()
    elif settings.replay_enabled:
        asyncio.create_task(replay_loop())


async def replay_loop():
    """Slow-motion replay of the labeled historical dataset + live agent loop."""
    global _scan_counter, _current_task
    step = 0
    while True:
        try:
            await asyncio.sleep(settings.replay_interval_sec)
            State.provider.step(1)
            step += 1

            # 1) follow-up on active signals (TP/SL tracking)
            _current_task = "Tracking active signals"
            for market in State.provider.markets():
                State.tracker.update_market(market)

            # 2) observe + analyze every time a new 15M candle closes
            if step % 3 == 0:
                user_ids = [u["id"] for u in State.store.list("users", limit=50)]
                for market in agent_core.scan_universe():
                    _current_task = f"Scanning {market}"
                    for uid in user_ids:
                        for tf in ("15M", "1H"):
                            await asyncio.to_thread(State.engine.scan, uid, market, tf, log_activity=False)
                    agent_core.log_scanning([market], "15M")

            # 3) periodic learning pass over newly completed signals
            if step % 40 == 0:
                _current_task = "Reviewing completed signals"
                from .learning.analysis import analyze_closed_signals
                from .learning.hypotheses import propose_from_lessons
                for uid in {u["id"] for u in State.store.list("users", limit=50)}:
                    analyze_closed_signals(uid)
                    propose_from_lessons(uid, max_new=1)

            _current_task = "Monitoring markets"
        except asyncio.CancelledError:
            raise
        except Exception as e:  # never let the loop die
            agent_core.log(f"Agent loop warning: {type(e).__name__}: {e}", kind="WARN")
            await asyncio.sleep(2)


_users_cache: list = []
_users_cache_ts = 0.0


def _users_cached():
    """User id list, cached 10 min (avoids a Firestore read every loop tick)."""
    global _users_cache, _users_cache_ts
    if not _users_cache or time.time() - _users_cache_ts > 600:
        try:
            _users_cache[:] = [u["id"] for u in State.store.list("users", limit=50)]
            _users_cache_ts = time.time()
        except Exception:
            pass
    return _users_cache or []   # no users -> nothing to scan (never invent demo data)


async def warm_cache():
    """Pre-fetch the working set (respects provider rate limits) so the first
    UI request is served from cache."""
    for market in agent_core.scan_universe():
        for tf in ("5M", "15M", "1H", "4H"):
            try:
                await asyncio.to_thread(State.provider.get_candles, market, tf, 400)
            except Exception:
                pass


def sleep_to_boundary(now: float, period: float = 900.0, lead: float = 2.0,
                      cap: float = 60.0) -> float:
    """Sleep until just after the next candle boundary (max one loop period).

    The old fixed 60s tick meant a candle closing at HH:00 could sit unseen
    until HH:01:00 - the order reached the broker up to a minute (worse under
    load) after the strategy moment. Waking at boundary+2s cuts that to
    seconds; away from boundaries the loop still ticks at the usual cadence.
    """
    return min(cap, max(2.0, (now // period + 1) * period + lead - now))


def _start_scheduler_watchdog() -> None:
    """Free-host hardening (2026-12-06): the old Render service sat for ~49 h
    with a frozen scheduler (health showed last_tick_age_s=177327) while the
    HTTP side kept answering, so pingers never noticed. If the loop has not
    ticked for SCHEDULER_STALL_EXIT_S (default 45 min) the process exits and
    the host restarts the container. 0 disables."""
    import os, threading
    limit = int(os.getenv("SCHEDULER_STALL_EXIT_S", "2700") or 0)
    if limit <= 0:
        return

    def _watch():
        boot = time.time()
        while True:
            time.sleep(60)
            last = _last_loop_tick or boot
            if time.time() - last > limit:
                print(f"[watchdog] scheduler stalled for {int(time.time() - last)}s "
                      f"(task: {_current_task}) - exiting so the host restarts us", flush=True)
                os._exit(3)

    threading.Thread(target=_watch, name="scheduler-watchdog", daemon=True).start()


async def live_loop():
    """Real-market agent loop: track active signals every minute, scan on
    every closed 15M/1H candle boundary, run a learning pass every ~6h."""
    global _scan_counter, _current_task, last_deal_sync, _last_loop_tick
    last_scan_15m = 0
    last_scan_1h = 0
    last_learning = 0.0
    last_research_engine = 0.0   # Research Intelligence upgrade (2026-10-08)
    last_portfolio_guard = 0.0   # NEW BOOK v2 $90 floating-loss close-all (guide 3.7)
    last_trade_manager = 0.0     # NEW BOOK v2 trade manager (limit/partials/time exits)
    last_accounts_monitor = 0.0  # LILFISH+PROP 60s per-account heartbeat
    last_deal_sync = 0.0
    while True:
        try:
            await asyncio.sleep(sleep_to_boundary(time.time()))
            now = time.time()
            _last_loop_tick = now
            _current_task = "Tracking active signals"
            try:
                from .execution.slot_health import poll_extra_slots
                await asyncio.to_thread(poll_extra_slots)
            except Exception:
                pass
            for market in agent_core.scan_universe():
                await asyncio.to_thread(State.tracker.update_market, market)

            # AI trade manager (post-entry only; self-gated by ai_manage_enabled)
            try:
                from .aimanager.engine import get_manager
                mgr = get_manager()
                for uid in _users_cached():
                    await asyncio.to_thread(mgr.tick, uid)
            except Exception:
                pass

            # TP-leak audit (P4): throttled per user; findings -> ledger +
            # owner notification. Read-only over trading state.
            try:
                from .execution import tp_audit as _tp_audit
                for uid in _users_cached():
                    await asyncio.to_thread(_tp_audit.run_throttled, uid)
            except Exception:
                pass

            # news pre-alerts (Telegram) + daily morning brief - best effort, off the event loop
            def _news_job():
                from .market_data.calendar import pre_alerts, label as cal_label
                from .notifications.service import notify as _notify
                for ev in pre_alerts():
                    for uid in _users_cached():
                        _notify(uid, "NEWS_ALERT", "⚠️ High-impact news in ~15 min", cal_label(ev))

            def _brief_job():
                from .agent.brief import maybe_push_daily
                for uid in _users_cached():
                    maybe_push_daily(uid)

            try:
                await asyncio.to_thread(_news_job)
            except Exception:
                pass
            try:
                await asyncio.to_thread(_brief_job)
            except Exception:
                pass

            # Challenge guard: warn, and at a hard limit flatten + lock.
            # A failed tick does not open the gate; the entry path fails closed
            # on its own when rules are enabled.
            def _risk_job():
                from .risk.runtime import tick_user
                for uid in _users_cached():
                    try:
                        tick_user(uid)
                    except Exception as exc:
                        print(f"[risk] {uid} {type(exc).__name__}", flush=True)

            try:
                await asyncio.to_thread(_risk_job)
            except Exception:
                pass

            # MT5 deal sync every ~5 min: confirm closed trades from the broker
            try:
                if now - last_deal_sync > 300:
                    last_deal_sync = now
                    from .execution.mt5 import expire_stale_commands, sync_deals
                    await asyncio.to_thread(expire_stale_commands)
                    for uid in _users_cached():
                        try:
                            await asyncio.to_thread(sync_deals, uid)
                        except Exception as exc:
                            print(f"[deal-sync] user {uid} failed: {type(exc).__name__}: {exc}", flush=True)
            except Exception:
                pass

            # LILFISH + PROP PACKAGE (owner 2026-12-31): the per-account
            # runtime tick every ~10s (spec 5-15s) - engine daily resets /
            # trailing floor, floating guard (immediate flatten on
            # EMERGENCY_FLATTEN), persistent trade-manager step, and
            # closed-trade reporting. Supersedes the single-account
            # managed_tick + $90 portfolio guard (engines own the caps now).
            if now - last_trade_manager > 10:
                last_trade_manager = now
                try:
                    from .execution.accounts import accounts_tick
                    await asyncio.to_thread(accounts_tick)
                except Exception as _at_exc:
                    print(f"[accounts] tick failed: {type(_at_exc).__name__}: {_at_exc}",
                          flush=True)

            # LILFISH + PROP package: 60s per-account heartbeat (bridge up,
            # terminal connected, Algo Trading ON, login guard, feed fresh,
            # self-check ok) -> throttled Telegram alerts on failure.
            if now - last_accounts_monitor > 60:
                last_accounts_monitor = now
                try:
                    from .execution.accounts import accounts_monitor_tick
                    await asyncio.to_thread(accounts_monitor_tick)
                except Exception as _am_exc:
                    print(f"[accounts] monitor failed: {type(_am_exc).__name__}: {_am_exc}",
                          flush=True)

            cur_15m = int(now // 900)
            if cur_15m != last_scan_15m:
                last_scan_15m = cur_15m
                user_ids = _users_cached()
                from .market_data.calendar import is_blackout
                for market in agent_core.scan_universe():
                    _current_task = f"Scanning {market}"
                    try:  # candle storage - runs even in blackout, warms provider cache for scans
                        from .market_data import candle_store
                        df15 = await asyncio.to_thread(State.provider.get_candles, market, "15M", candle_store.KEEP)
                        await asyncio.to_thread(candle_store.record, market, df15)
                        if df15 is not None:
                            from .learning import regime as regime_mod
                            await asyncio.to_thread(regime_mod.record, market, df15)
                    except Exception:
                        pass
                    try:
                        blocked, ev = is_blackout(market)
                    except Exception:
                        blocked, ev = False, None
                    if blocked:
                        agent_core.log(f"News blackout - skipping {market} "
                                       f"({ev['country']} {ev['title']})", kind="NEWS", market=market)
                        continue
                    for uid in user_ids:
                        for tf in agent_core.user_signal_timeframes(uid):
                            await asyncio.to_thread(State.engine.scan, uid, market, tf, log_activity=False)
                    agent_core.log_scanning([market], "15M")
                _current_task = "Monitoring markets"

            # Background Research Engine: discover -> extract -> reconstruct
            # -> test -> validate -> shadow -> evidence report. Bounded tick,
            # autonomous (no user interruption), never touches live trading.
            if now - last_research_engine > 900:
                last_research_engine = now
                try:
                    from .research.engine import tick as research_tick
                    res_tick = await asyncio.to_thread(research_tick)
                    if res_tick.get("advanced") or res_tick.get("discovered"):
                        agent_core.log(
                            f"Research engine: {res_tick.get('discovered')} discovered, "
                            f"{res_tick.get('advanced')} advanced"
                            + (f" -> {res_tick.get('stages')}" if res_tick.get("stages") else ""),
                            kind="INFO")
                except Exception as _re:
                    agent_core.log(f"Research engine tick failed: "
                                   f"{type(_re).__name__}: {_re}", kind="WARN")

            cur_1h = int(now // 3600)
            if cur_1h != last_scan_1h:
                last_scan_1h = cur_1h
                _current_task = "Tracking active signals"

            if now - last_learning > 6 * 3600:
                last_learning = now
                try:  # Research Lab: discover new one-variable-testable patterns
                    for _uid in _users_cached():
                        await asyncio.to_thread(
                            __import__("app.learning.research", fromlist=["discover"]).discover,
                            _uid)
                except Exception:
                    pass
                _current_task = "Reviewing completed signals"
                from .learning.analysis import analyze_closed_signals
                from .learning.hypotheses import propose_from_lessons
                for uid in {u["id"] for u in State.store.list("users", limit=50)}:
                    analyze_closed_signals(uid)
                    propose_from_lessons(uid, max_new=1)
                    # P8 automated research cycle (bounded; results become
                    # [REVIEW] recommendations - never applied automatically
                    try:
                        await asyncio.to_thread(run_research_cycle, settings.owner_user_id)
                    except Exception:
                        pass
                _current_task = "Monitoring markets"
        except asyncio.CancelledError:
            raise
        except Exception as e:  # never let the loop die
            agent_core.log(f"Agent loop warning: {type(e).__name__}: {e}", kind="WARN")
            await asyncio.sleep(5)


# Firestore daily-quota exhaustion -> honest 503 everywhere, never a 500.
_QE = getattr(type(get_store()), "_QuotaExhausted", None)
if _QE is not None:
    from fastapi.responses import JSONResponse

    # Unhandled route exceptions: log to agent activity (readable via
    # /api/agent/activity) so prod failures are diagnosable - 2026-10-08.
    from fastapi import Request as _Req
    from fastapi.responses import JSONResponse as _JSONR
    import traceback as _tb

    @app.exception_handler(Exception)
    async def _unhandled(_request: _Req, exc: Exception):
        try:
            agent_core.log(f"Unhandled error on {_request.url.path}: "
                           f"{type(exc).__name__}: {exc} | "
                           f"{_tb.format_exc()[-600:]}", kind="ERROR")
        except Exception:
            pass
        return _JSONR(status_code=500, content={"detail": "Internal Server Error"})

    @app.exception_handler(_QE)
    async def quota_exhausted_handler(request, exc):
        return JSONResponse(
            status_code=503,
            content={"detail": "Database daily quota reached - the app pauses until the daily reset. All data is safe."},
        )


_bridge_probe = {"ts": 0.0, "reachable": None, "latency_ms": None}


@app.get("/api/health")
def health():
    """Liveness + component truth (Phase 4). Existing keys preserved; new
    `components` block is honest: CONFIGURED is reported separately from
    REACHABLE, probes are cached 60s so this stays cheap."""
    comps: dict = {}
    try:
        comps["store"] = {"kind": type(get_store()).__name__}
    except Exception:
        comps["store"] = {"kind": "unavailable"}
    from .execution.mt5 import exec_hard_off as _eho
    comps["execution"] = {"mode": "signals_only" if _eho() else settings.execution_mode,
                          "bridge_configured": bool(settings.bridge_url)}
    if settings.bridge_url:
        now = time.time()
        if now - _bridge_probe["ts"] > 60:
            ok, lat = False, None
            try:
                from .execution.mt5 import bridge_get
                t0 = time.time()
                data = bridge_get("/account", timeout=2.5) or {}
                ok = "balance" in data
            except Exception:
                ok = False
            finally:
                lat = round((time.time() - t0) * 1000, 1) if 't0' in dir() else None
            _bridge_probe.update(ts=now, reachable=ok, latency_ms=lat)
        comps["bridge"] = {"reachable": _bridge_probe["reachable"],
                           "latency_ms": _bridge_probe["latency_ms"]}
    comps["brain_v2"] = bool(settings.brain_v2_enabled)
    comps["scheduler"] = {
        "last_tick_age_s": (round(time.time() - _last_loop_tick, 1)
                            if _last_loop_tick else None)}
    import os as _os
    _commit_raw = (_os.getenv("RENDER_GIT_COMMIT") or _os.getenv("GIT_SHA")
                   or _os.getenv("FXM_GIT_COMMIT") or "")
    comps["commit"] = _commit_raw[:7] if _commit_raw else None
    return {"ok": True, "app": settings.app_name,
            "provider": State.provider.name if State.provider else None,
            "demo": State.provider.is_demo if State.provider else True,
            "components": comps}


@app.get("/api/agent/current-task")
def current_task():
    return {"task": _current_task}
