"""Signal engine (SPEC §6, §7, §14, §15, §55).

Scans markets through the MarketDataProvider, runs every ACTIVE strategy
module, applies agent guards (anti-overtrading, sessions, min R:R) and creates
fully-explained signal records. If there is no valid setup: "No qualifying
setup. Capital protected." is a valid outcome - the goal NEVER forces a trade.
"""
from __future__ import annotations

import logging

import pandas as pd
from typing import Any, Dict, List, Optional

from ..config import session_of, settings

SESSION_NAMES = ("Asian", "London", "NewYork", "Late")

# Walls that turn signals into EXTRA SIGNALS (recorded + notified, never
# auto-entered - SS22/SS26). The prop MAX-total-drawdown wall is deliberately
# NOT in this set: a blown account stops signal generation entirely.
EXTRA_WALL_REASONS = {"daily profit target reached", "daily loss limit reached",
                      "max daily loss reached", "prop daily drawdown buffer reached"}
DEFAULT_SESSION_HOURS = {"Asian": (0, 8), "London": (8, 13),
                         "NewYork": (13, 21), "Late": (21, 24)}
_UTC_LIKE = ("", "UTC", "GMT", "ETC/UTC", "UTC+0")


def strategy_sessions_allowed(sdoc: dict, session: str) -> bool:
    """P7: a strategy may restrict itself to specific sessions via its doc
    field `sessions` (list of session names). Empty/missing = all sessions."""
    allowed = sdoc.get("sessions")
    if not allowed:
        return True
    return (session or "") in allowed


def session_windows(risk: dict) -> dict:
    """Built-in UTC windows overridden by the user's session_hours."""
    out = dict(DEFAULT_SESSION_HOURS)
    for k, v in (risk.get("session_hours") or {}).items():
        if k in out and isinstance(v, (list, tuple)) and len(v) == 2:
            out[k] = (int(v[0]), int(v[1]))
    return out


def effective_session_name(risk: dict, utc_ts) -> Optional[str]:
    """Session name for utc_ts under the user's session customization.

    Returns None when the user has NO customization (caller keeps the
    server-computed default). Returns '' when the instant falls in a gap
    between configured windows - an honest 'no session', never invented."""
    tz_name = str(risk.get("session_tz") or "UTC").strip()
    if not (risk.get("session_hours") or {}) and tz_name.upper() in _UTC_LIKE:
        return None
    ts = pd.Timestamp(utc_ts)
    if ts.tzinfo is None:
        ts = ts.tz_localize("UTC")
    if tz_name.upper() not in _UTC_LIKE:
        try:
            from zoneinfo import ZoneInfo
            ts = ts.tz_convert(ZoneInfo(tz_name))
        except Exception:
            pass  # tz was validated at the API; eval-time failure falls back to UTC
    h = int(ts.hour)
    for name in SESSION_NAMES:
        a, b = session_windows(risk)[name]
        if a <= h < b:
            return name
    return ""
from ..db.store import get_store
from ..learning.versions import active_params, active_version
from ..notifications.service import notify
from ..strategies import all_strategies, get_strategy
from ..strategies.base import validate_candidate


def volatility_regime(rank: float) -> str:
    if pd.isna(rank):
        return "unknown"
    if rank < 0.33:
        return "low"
    if rank > 0.75:
        return "high"
    return "normal"


def _contract_check(candidate, strategy):
    """Signal contract enforcement (owner spec 2026-11-02, sections 4+8).

    Single choke point for EVERY strategy - the research-candidate adapters
    override detect_signal and would bypass a base-class-only gate. Stamps
    missing identity fields (never touches levels/rules) and refuses an
    incoherent candidate before guards/risk/execution can see it."""
    try:
        if not getattr(candidate, "strategy_version", ""):
            candidate.strategy_version = str(getattr(strategy, "version", ""))
        if not getattr(candidate, "timestamp", ""):
            candidate.timestamp = str(getattr(candidate, "candle_time", ""))
        # declared-markets rule: a strategy that pins its markets never
        # signals outside them (the gold pair is XAUUSD-only per its guide)
        mkts = getattr(strategy, "markets", None) or []
        if mkts and getattr(candidate, "market", None) not in mkts:
            logging.getLogger("fxm.strategies").warning(
                "%s: candidate on %s refused - market not in the strategy's "
                "declared markets %s", getattr(candidate, "strategy_id", "?"),
                getattr(candidate, "market", "?"), list(mkts))
            return None
        reason = validate_candidate(candidate)
        if reason:
            logging.getLogger("fxm.strategies").warning(
                "%s: invalid candidate on %s %s refused: %s",
                getattr(candidate, "strategy_id", "?"),
                getattr(candidate, "market", "?"),
                getattr(candidate, "timeframe", "?"), reason)
            return None
        return candidate
    except Exception:
        return None


class SignalEngine:
    def __init__(self, provider):
        self.provider = provider
        self._tf_warn_ts: dict = {}         # (sid, market, tf) -> last warn time

    # ------------------------------------------------------------------
    def scan(self, user_id: str, market: str, timeframe: str,
             log_activity: bool = True) -> List[Dict[str, Any]]:
        store = get_store()
        created: List[Dict[str, Any]] = []
        df = self.provider.get_candles(market, timeframe, limit=1600)
        if df is None or len(df) < 300:
            # ALWAYS visible - silent data starvation masked a cache bug before
            self._log(f"Market data unavailable for {market} {timeframe} "
                      f"({0 if df is None else len(df)} bars). Signal generation paused.",
                      kind="DATA", market=market)
            return []
        # Data-gap protection (VPS-readiness): an unresolved hole in the
        # recent candle series invalidates EMA/crossover continuity. No
        # candles are fabricated and no signal is generated - the gap is
        # logged and backfill resolves it. Weekend/holiday spans are
        # market closure, not gaps (integrity handles that).
        try:
            from ..market_data.integrity import series_is_trustworthy
            check = series_is_trustworthy([int(pd.Timestamp(x).timestamp())
                                           for x in df.index], timeframe, 300)
            if not check["ok"] and check["reason"] in ("data_gap", "malformed_series"):
                # one repair attempt before pausing: splice the missing bars
                # from the alternate feed (incident 2026-09-23/24 - an
                # unrepaired 45-min hole paused XAUUSD signals for hours and
                # the EMA crossovers inside it were lost forever)
                try:
                    from ..market_data.gap_repair import backfill_gaps
                    df, added = backfill_gaps(df, market, timeframe)
                    if added:
                        self._log(f"Gap backfilled for {market} {timeframe} "
                                  f"(+{added} bars from the alternate feed). "
                                  "Scanning resumes.", kind="DATA", market=market)
                except Exception:
                    pass
                check = series_is_trustworthy([int(pd.Timestamp(x).timestamp())
                                               for x in df.index], timeframe, 300)
                if not check["ok"] and check["reason"] in ("data_gap", "malformed_series"):
                    self._log(f"Data integrity: {check['reason']} on {market} {timeframe} "
                              f"({check['detail']}). Signal generation paused - "
                              "waiting for clean candles.",
                              kind="DATA", market=market)
                    return []
        except Exception:
            pass  # integrity is a safety ADD-ON; never break scanning on its failure
        higher = self.provider.higher_frames(market, timeframe)
        session = session_of(pd.Timestamp(df.index[-1]).hour)

        for sid, strategy in all_strategies().items():
            sdoc = store.list("strategies", filters={"id": sid}, limit=1)
            if sdoc and sdoc[0].get("status") != "ACTIVE":
                continue
            if sdoc and not strategy_sessions_allowed(sdoc[0], session):
                continue    # P7: per-strategy session gate (audited config)
            params = active_params(sid)
            # PER-STRATEGY ENTRY TIMEFRAME (owner request 2026-10-25): a
            # strategy doc may override the timeframe the strategy executes
            # on. The scan fetches that frame (cached - one slot per
            # (market, tf)) and hands the strategy BOTH the frame and the
            # hint via params; bridged adapters resolve their context from
            # it, frame-native strategies simply run on the given bars.
            scan_df, scan_tf, scan_higher = df, timeframe, higher
            eff_tf = sdoc[0].get("entry_timeframe") if sdoc else None
            # deep-history strategies (the gold pair's D1 SMA200 regime,
            # guide section 3) fetch more bars than the standard scan
            from ..risk import strategy_rules as _srr_mod
            _scan_limit = int(_srr_mod.rules_for(sid).get("scan_bars") or 1600)
            if eff_tf and eff_tf != timeframe:
                import time as _time
                # R15 noise-boundary feed discipline (IMPLEMENTATION_GUIDE-2
                # section 2): M1 strategies scan ONLY at the ET checkpoints
                # 10:01..15:01 America/New_York, weekdays - the 45k-bar M1
                # fetch is too heavy for the data budget at any other time.
                if eff_tf == "1M":
                    from zoneinfo import ZoneInfo as _ZI
                    import datetime as _dt
                    _et = _dt.datetime.now(_ZI("America/New_York"))
                    _ckpt = (_et.weekday() < 5 and _et.hour in (10, 11, 12, 13, 14, 15)
                             and _et.minute in (1, 16, 31, 46)
                             and not (_et.hour == 15 and _et.minute != 1))
                    if not _ckpt:
                        continue
                df_e = self.provider.get_candles(market, eff_tf, limit=_scan_limit)
                # OWNER DIRECTIVE 2026-12-30 (#2): R15 runs on the BROKER's
                # M1 bars ONLY - a QQQ/other proxy trades at a different
                # price scale, so its boundaries and stops would be wrong.
                # No broker data -> skip the signal (never approximate).
                if sid.startswith("strategy_r15_") \
                        and (df_e is None or df_e.attrs.get("feed") != "broker"):
                    last = self._tf_warn_ts.get((sid, market, eff_tf), 0)
                    if _time.time() - last > 3600:
                        self._log(f"{sid}: broker M1 unavailable - signal skipped "
                                  f"(no-proxy rule, owner directive 2026-12-30).",
                                  kind="DATA", market=market)
                        self._tf_warn_ts[(sid, market, eff_tf)] = _time.time()
                    continue
                if df_e is None or len(df_e) < 300:
                    last = self._tf_warn_ts.get((sid, market, eff_tf), 0)
                    if _time.time() - last > 21600:      # one row / 6h max
                        self._log(
                            f"{sid}: configured timeframe {eff_tf} has no deep "
                            f"history on {market} yet - skipped this pass.",
                            kind="DATA", market=market)
                        self._tf_warn_ts[(sid, market, eff_tf)] = _time.time()
                    continue
                scan_higher = self.provider.higher_frames(market, eff_tf)
                scan_df, scan_tf = df_e, eff_tf
            if eff_tf:
                params = {**(params or {}), "entry_tf": eff_tf}
            # broker-server bar labels -> true UTC for the gold trio
            # (guides define sessions in UTC; bridge stamps server time)
            if sid in _srr_mod.SERVER_TZ_IDS:
                params = {**(params or {}),
                          "server_utc_offset_hours": self._server_utc_offset()}
            if _scan_limit != 1600 and scan_df is df:
                scan_df = self.provider.get_candles(market, scan_tf,
                                                    limit=_scan_limit)
                if scan_df is None or len(scan_df) < 300:
                    continue
                scan_higher = self.provider.higher_frames(market, scan_tf)
            candidate = strategy.detect_signal(
                scan_df, market, scan_tf, params=params,
                higher_frames=scan_higher,
                score_context={"session": session})
            if candidate is None:
                continue
            candidate = _contract_check(candidate, strategy)
            if candidate is None:
                continue   # invalid signal - never reaches risk/execution
            # guide section 2: reject R15 candidates not built from true M1
            if str(candidate.strategy_id or "").startswith("strategy_r15_") \
                    and not (candidate.metadata or {}).get("input_is_m1", False):
                self._log(f"{candidate.strategy_id}: candidate without M1 input "
                          f"rejected (guide section 2).", kind="DATA", market=market)
                continue

            ok, reason = self._guards(user_id, candidate, session)
            if not ok:
                if reason in EXTRA_WALL_REASONS:
                    # SS22/SS23: still a REAL strategy signal - record it as an
                    # EXTRA SIGNAL and notify; automatic entry stays disabled
                    # (the executor refuses it independently - belt & braces).
                    sig = self._create_signal(user_id, strategy, candidate,
                                              session, df, wall_reason=reason)
                    if sig:
                        created.append(sig)
                    continue
                self._log(f"Candidate on {market} {timeframe} rejected: {reason}",
                          kind="REJECTED", market=market)
                continue

            sig = self._create_signal(user_id, strategy, candidate, session, df)
            if sig:
                created.append(sig)
        return created

    # ------------------------------------------------------------------
    def _guards(self, user_id: str, candidate, session: str) -> tuple:
        """Risk controls are for signal filtering and guidance (SPEC §35, §55)."""
        store = get_store()
        risk_cfg = store.list("settings", filters={"userId": user_id, "kind": "risk"}, limit=1)
        risk = risk_cfg[0] if risk_cfg else {
            "allowed_markets": ["XAUUSD", "NAS100", "EURUSD", "GBPUSD", "USDJPY"],
            "sessions": ["London", "NewYork", "Asian", "Late"],
            "max_signals_per_day": 6, "min_rr": 1.5, "max_daily_loss_pct": 3.0,
        }
        if candidate.market not in risk.get("allowed_markets", candidate.market):
            return False, "market not in allowed list"
        # per-user session customization (tz / custom windows): recompute for
        # this candle; None = user has no customization, keep server default
        eff = effective_session_name(risk, getattr(candidate, "candle_time", None))
        if eff is not None:
            session = eff
        # SS31 matrix: a market entry REPLACES the global list; missing = global
        matrix = risk.get("market_sessions") or {}
        row = matrix.get(candidate.market)
        # NOTE: None-check, not `or` - an EMPTY row is an explicit per-market
        # pause and must NOT fall back to the global session list
        allowed_sessions = row if row is not None else \
            risk.get("sessions", ["London", "NewYork", "Asian", "Late"])
        if session == "" or session not in allowed_sessions:
            if candidate.market in matrix:
                return False, f"{session or 'No'} session not enabled for {candidate.market} (per-market rule)"
            return False, f"{session} session not selected"
        today = pd.Timestamp.utcnow().strftime("%Y-%m-%d")
        todays = store.count("signals", filters={"userId": user_id, "day": today},
                             fresh=True)   # never reject on a stale cached count
        if todays >= int(risk.get("max_signals_per_day", 6)):
            self._log("Daily signal cap reached. Capital protected.", kind="RISK")
            return False, "daily signal cap reached"
        # strategy-scoped floor; evaluated id-first with a None guard so
        # trail-only candidates (no fixed TP, rr_primary None) never crash
        if candidate.strategy_id == "strategy_1_zero_lag" and \
                candidate.rr_primary is not None and \
                candidate.rr_primary < float(risk.get("min_rr", 1.5)):
            return False, f"R:R 1:{candidate.rr_primary:.1f} below minimum"
        # daily loss limit - prop-firm aware (user request 2026-09-17)
        acct_type = str(risk.get("account_type", "personal") or "personal").lower()
        prop = risk.get("prop_rules") or {}
        personal_limit = abs(float(risk.get("max_daily_loss_pct", 3.0)))
        if acct_type == "propfirm":
            dd = abs(float(prop.get("daily_drawdown_pct", 5.0) or 5.0))
            buf = min(max(float(prop.get("daily_dd_buffer_pct", 20.0) or 0.0), 0.0), 50.0)
            # the tighter of: the user's personal daily limit, the prop daily DD
            # with its safety buffer applied (stop before breaching the rule)
            eff_daily_limit = min(personal_limit, dd * (1.0 - buf / 100.0))
        else:
            eff_daily_limit = personal_limit

        goals = store.list("agent_goals", filters={"userId": user_id}, limit=1)
        if goals:
            completed = store.list("signals", filters={"userId": user_id, "day": today,
                                                       "completed": True}, limit=200)
            daily_r = sum(s.get("r_multiple", 0.0) for s in completed)
            risk_pct = float(risk.get("risk_per_trade_pct", 1.0))
            daily_pl_pct = daily_r * risk_pct
            if daily_pl_pct <= -eff_daily_limit:
                if acct_type == "propfirm":
                    self._log("Prop daily drawdown protection: today's result is at "
                              "the safety buffer of the daily limit. No new signals "
                              "today - the account rule stays intact.", kind="RISK")
                    return False, "prop daily drawdown buffer reached"
                self._log("Maximum daily loss reached. Capital protected - no new "
                          "signals today.", kind="RISK")
                return False, "max daily loss reached"
            if acct_type == "propfirm":
                tdd = abs(float(prop.get("max_total_drawdown_pct", 10.0) or 10.0))
                all_completed = store.list("signals", filters={"userId": user_id,
                                                               "completed": True},
                                           limit=1000)
                total_pl_pct = sum(s.get("r_multiple", 0.0) for s in all_completed) * risk_pct
                buf = min(max(float(prop.get("daily_dd_buffer_pct", 20.0) or 0.0), 0.0), 50.0)
                if total_pl_pct <= -tdd * (1.0 - buf / 100.0):
                    self._log("Prop maximum drawdown protection reached. Signal "
                              "generation stopped - review the account phase.",
                              kind="RISK")
                    return False, "prop max drawdown buffer reached"
        # account-level USD walls (SS21-SS26) - computed from real records
        try:
            from .daily import daily_state, wall_reason
            st = daily_state(user_id, risk=risk)
            wr = wall_reason(st, risk)
            if wr:
                if "profit target" in wr:
                    self._log(f"Daily profit target reached (+${st['total_usd']:,.2f}). "
                              "Signals continue as EXTRA SIGNALS - automatic entry "
                              "disabled.", kind="RISK")
                else:
                    self._log(f"Daily loss limit reached (${st['total_usd']:,.2f}). "
                              "Signals continue as EXTRA SIGNALS - automatic entry "
                              "disabled.", kind="RISK")
                return False, wr
        except Exception:
            pass  # wall accounting must never break signal generation
        return True, ""

    # ------------------------------------------------------------------
    def _create_signal(self, user_id, strategy, cand, session, df,
                       wall_reason: str = "") -> Optional[dict]:
        store = get_store()
        # BUGFIX (2026-09-19): dedupe must be PER USER. The filter used to omit
        # userId, so once ANY user received a signal for a candle, every other
        # user's scan was silently deduped - with one shared engine loop the
        # first-scanned user got everything and the others got nothing (the
        # owner's 'only gold signals' report). Same guard, scoped to the user.
        dedupe = store.list("signals", filters={
            "userId": user_id, "strategy_id": cand.strategy_id, "market": cand.market,
            "timeframe": cand.timeframe, "candle_time": cand.candle_time}, limit=1)
        if dedupe:
            return None

        # DOUBLE-SIGNAL GUARD (owner request 2026-10-09): the per-candle
        # dedupe above only blocks the SAME candle - a persistent supply/
        # demand zone re-fired the identical setup on every 15-minute scan
        # (00:01, 00:16, 00:31, 00:46 ...). The same strategy / market /
        # timeframe / direction may not re-signal inside the cooldown
        # window. The signal is skipped entirely (no Telegram, no journal
        # noise); the zone remains visible on the chart.
        try:
            cutoff = (pd.Timestamp.now(tz="UTC") - pd.Timedelta(
                minutes=max(0, int(settings.signal_cooldown_min)))).isoformat()
            last = store.list("signals", filters={
                "userId": user_id, "strategy_id": cand.strategy_id,
                "market": cand.market, "timeframe": cand.timeframe,
                "direction": cand.direction}, limit=1)
            if last and str(last[0].get("createdAt") or "") >= cutoff:
                self._log(
                    f"Double signal suppressed: {cand.market} {cand.direction} "
                    f"{strategy.short_name} already signalled at "
                    f"{str(last[0].get('createdAt'))[:16]} (cooldown "
                    f"{settings.signal_cooldown_min} min).",
                    kind="SIGNAL", market=cand.market)
                return None
        except Exception:
            pass  # dedupe must never break signal generation

        day = pd.Timestamp.utcnow().strftime("%Y-%m-%d")
        seq = store.count("signals", filters={"day": day}) + 1
        signal_id = f"SIG-{day.replace('-', '')}-{seq:03d}"
        for _ in range(5):   # id must be globally unique even under races
            if not store.list("signals", filters={"signal_id": signal_id}, limit=1):
                break
            seq += 1
            signal_id = f"SIG-{day.replace('-', '')}-{seq:03d}"

        try:
            vr_series = strategy._volatility_rank(
                strategy.compute(df, cand.params))
            vr = float(vr_series.iloc[-1]) if len(vr_series) else 0.5
        except Exception:
            vr = 0.5

        tps = cand.tps + [None] * (3 - len(cand.tps))
        doc = store.create("signals", {
            "userId": user_id,
            "signal_id": signal_id,
            "day": day,
            "strategy_id": cand.strategy_id,
            "strategy_name": strategy.short_name,
            "strategy_version": active_version(cand.strategy_id),
            "market": cand.market,
            "timeframe": cand.timeframe,
            "direction": cand.direction,
            "entry": cand.entry,
            "entry_zone": cand.entry_zone,
            "sl": cand.sl,
            "tp1": tps[0], "tp2": tps[1], "tp3": tps[2],
            "risk": cand.risk,
            "rr_primary": cand.rr_primary,
            "score": cand.score,
            "score_components": cand.score_components,
            "reason": cand.analysis,
            "checks": cand.checks,
            "mtf": cand.mtf,
            "market_conditions": {
                "session": session,
                "volatility_regime": volatility_regime(vr),
                "price": cand.entry,
            },
            "candle_time": cand.candle_time,
            # Strategy machine fields (harmless for other strategies):
            **{k: v for k, v in (getattr(cand, "extra", None) or {}).items()
               if k in ("setup_state", "setup_stage", "entry_timeframe",
                        "sweep_timeframe", "bos_timeframe", "setup_key",
                        # S2 Supply & Demand + FVG (v2) - the WHY payload
                        "zone_type", "zone_high", "zone_low", "displacement_time",
                        "fvg_type", "fvg_high", "fvg_low", "fvg_mid",
                        "fvg_created_time", "retest_time", "entry_method",
                        "session", "atr", "setup_sequence",
                        # locked management plans (gold pair guide 2026-11-02)
                        "management_plan", "max_hold_bars",
                        "max_open_positions",
                        # GOLDASIA locked plan (guide GOLDASIA section 4)
                        "be_trigger_r", "be_lock_r", "session_close_utc",
                        # FINAL BOOK locked plans (guide FINAL 2026-11-17):
                        # the engine reads every plan value from the
                        # candidate - never hard-codes its own numbers
                        "be_lock_r", "trail_start_r", "trail_dist_r",
                        "exit_deadline_utc", "max_hold_minutes",
                        "hold_business_days", "no_fixed_tp",
                        "rr_placeholder", "friday_flatten_utc",
                        "risk_weight", "max_spread", "max_spread_usd",
                        "skip_nfp", "probationary", "start_paused")},
            # NEW BOOK v2 (guide-2): the trade manager reads order_type,
            # limit_price, limit_expires_utc, flat_time_utc, input_is_m1
            # from HERE - metadata must survive on the doc (restart-safe).
            "metadata": dict(getattr(cand, "metadata", None) or {}),
            "dna": None,                # Signal DNA snapshot (filled right below)
            "forensics": None,          # filled automatically on completion
            "adaptive": None,           # Adaptive Quality (filled right below)
            "status": "ACTIVE",
            "tp_hits": 0,
            "r_multiple": 0.0,
            "outcome": None,
            "completed": False,
            "user_action": None,        # entered | skipped | None
        })

        score_word = "SETUP QUALIFIED"
        _s2 = getattr(cand, "extra", None) or {}
        _tf_line = (f"\nSweep TF: {_s2['sweep_timeframe']} - BOS TF: {_s2['bos_timeframe']}"
                    f" - Entry TF: {_s2['entry_timeframe']}") if _s2.get("sweep_timeframe") else ""
        if not _tf_line and _s2.get("zone_type"):
            try:  # S2 Supply & Demand + FVG: explain the setup in one line
                _tf_line = (f"\n{_s2['zone_type'].title()} zone "
                            f"{float(_s2['zone_low']):,.5g}-{float(_s2['zone_high']):,.5g}"
                            f" | FVG {float(_s2['fvg_low']):,.5g}-{float(_s2['fvg_high']):,.5g} retested")
            except Exception:
                _tf_line = ""
        # STRICT MESSAGING (owner brief 2026-10-10, s.8A): a new-trade message
        # must carry instrument, direction, entry, SL, TP, RR, concise trade-
        # specific reasoning incl. market food 1H/4H levels, the invalidation
        # condition, and a probability ONLY when validated evidence exists.
        _tp0 = cand.tps[0] if cand.tps else None
        _rr = (abs(_tp0 - cand.entry) / cand.risk) if (_tp0 and cand.risk > 0) else None
        _mf_txt = ""
        _inv_txt = ""
        _prob_txt = ""
        try:
            from ..analysis.market_food import analyze as _mf
            _food = _mf(cand.market, provider=self.provider)
            _hl = _food.get("h1") or {}
            if _hl.get("ok"):
                _nxt = _hl.get("majors", []) + _hl.get("internal", [])
                _ahead = [lv for lv in _nxt
                          if (lv["price"] > cand.entry) == (cand.direction == "BUY")]
                if _ahead:
                    _n = min(_ahead, key=lambda lv: abs(lv["price"] - cand.entry))
                    _mf_txt = (f"\nLevels: nearest 1H {_n['side']} level "
                               f"{_n['price']:,.5g} ({_n['touches']} touches); "
                               f"4H {'OK' if (_food.get('h4') or {}).get('ok') else 'n/a'}.")
                else:
                    _mf_txt = "\nLevels: open structure - no mapped 1H level ahead."
        except Exception:
            pass
        try:
            if getattr(cand, "extra", None) and cand.extra.get("spec_id"):
                _inv_txt = f"\nInvalidation: the setup fails if SL {cand.sl:,.5g} is hit."
        except Exception:
            pass
        _trail = bool(getattr(cand, "extra", None) and cand.extra.get("trail_only"))
        if (_rr is None or _tp0 is None) and not _trail:
            raise ValueError("signal without valid TP cannot be messaged (s.8A)")
        if _trail:
            # Trail strategy (TrendBreak v2): NO fixed TP by rule - the s.8A
            # message carries the exit plan instead (5xATR trail + time exit).
            _xa = float((cand.extra or {}).get("atr") or 0)
            _exit_txt = (f"\nExit plan: {5.0 if not _xa else ''}5xATR trailing "
                         f"stop from best price (tighten-only)"
                         + (f" - trail starts {abs(cand.entry - 5.0 * _xa):,.5g} away"
                            if _xa > 0 else "")
                         + " + 240-bar time exit. NO fixed TP by rule "
                           "(owner Pine 2026-10-24); R:R open-ended.")
        try:
            from ..learning.probability import estimate as _prob_est
            closed = store.list("signals", filters={"completed": True}, limit=1000) or []
            _est = _prob_est(cand.strategy_id, cand.market, cand.direction,
                             (doc.get("market_conditions") or {}).get("atr_pct")
                             if isinstance(doc.get("market_conditions"), dict) else None,
                             closed)
            if _est.get("status") == "OK":
                _prob_txt = (f"\nTP-first probability (evidence, n={_est['n']}): "
                             f"{_est['p_tp']:.0%}")
                store.update("signals", doc["id"], {"tp_probability": _est})
            else:
                store.update("signals", doc["id"],
                             {"tp_probability": {"status": "INSUFFICIENT_EVIDENCE"}})
        except Exception:
            pass
        if _trail:
            notify(user_id, "NEW_SIGNAL",
                   f"{'🟢' if cand.direction == 'BUY' else '🔴'} {cand.market} {cand.direction}",
                   f"{strategy.short_name}\n"
                   f"Entry {cand.entry:,.5g} - SL {cand.sl:,.5g}."
                   f"{_exit_txt}{_mf_txt}{_inv_txt}\n"
                   f"Tap to view analysis.{_tf_line}",
                   signal_id=doc["id"])
        else:
            notify(user_id, "NEW_SIGNAL",
                   f"{'🟢' if cand.direction == 'BUY' else '🔴'} {cand.market} {cand.direction}",
                   f"{strategy.short_name}\n"
                   f"Entry {cand.entry:,.5g} - SL {cand.sl:,.5g} - "
                   f"TP {_tp0:,.5g}{'' if _rr is None else f' (RR 1:{_rr:.2f})'}."
                   f"{_mf_txt}{_inv_txt}{_prob_txt}\n"
                   f"Tap to view analysis.{_tf_line}",
                   signal_id=doc["id"])
        self._log(f"{strategy.short_name}: {cand.direction} signal on {cand.market} "
                  f"{cand.timeframe} approved for notification.",
                  kind="SIGNAL", market=cand.market)
        try:  # Signal DNA: full market snapshot at the exact signal moment
            from ..learning.dna import build as build_dna
            store.update("signals", doc["id"],
                         {"dna": build_dna(cand.market, cand.timeframe, df, cand.mtf)})
        except Exception:
            pass
        try:  # Adaptive Quality: evidence-based evaluation of this signal
            fresh = store.get("signals", doc["id"])
            if fresh:
                from ..learning.adaptive import evaluate_and_store
                evaluate_and_store(store, fresh)
        except Exception:
            pass
        if wall_reason:
            try:
                from .daily import daily_state
                st = daily_state(user_id)
                store.update("signals", doc["id"], {
                    "extra_signal": True,
                    "entry_blocked_reason": wall_reason,
                    "daily_pl_at_signal": st.get("total_usd"),
                    "execution_status": "EXTRA_SIGNAL_NOT_ENTERED",
                })
                wall_line = ("Daily profit target has already been reached."
                             if "profit target" in wall_reason else
                             "Daily loss limit reached.")
                tgt = st.get("daily_profit_target_usd") or 0
                lim = st.get("daily_loss_limit_usd") or 0
                tps_txt = " - ".join(
                    f"TP{i} {sig_tp:,.5g}" for i, sig_tp in
                    enumerate((tps[0], tps[1], tps[2]), start=1) if sig_tp)
                notify(user_id, "EXTRA_SIGNAL",
                       f"EXTRA SIGNAL - {cand.market} {cand.direction}",
                       f"{strategy.short_name} | {signal_id}\n"
                       f"{wall_line}\n"
                       f"Target: ${tgt:,.0f}" + (f" | Limit: -${lim:,.0f}" if lim else "") +
                       f" | Today's P/L: {st.get('total_usd', 0):+,.2f}\n"
                       f"Automatic entry: DISABLED\n"
                       f"Entry {cand.entry:,.5g} - SL {cand.sl:,.5g} - {tps_txt}",
                       signal_id=doc["id"])
            except Exception:
                pass
        self._log(f"User notified - {signal_id}.", kind="NOTIFY", market=cand.market)
        try:  # MT5 auto-execution (VPS bridge) - never blocks signal creation
            from ..execution.mt5 import execute_signal
            execute_signal(doc, user_id)
        except Exception:
            pass
        return store.get("signals", doc["id"])

    # ------------------------------------------------------------------
    def _server_utc_offset(self) -> float:
        """Hours to SUBTRACT from broker-stamped bar labels to get true UTC,
        read live from the bridge clock (quote time vs our UTC clock) so the
        EU DST switch (UTC+2 <-> UTC+3) needs no redeploy. Cached 1 h;
        falls back to the last known value, then +2.0 (Aqua winter time)."""
        import time as _time
        now = _time.time()
        if now - getattr(self, "_tz_off_ts", 0.0) < 3600:
            return getattr(self, "_tz_off", 2.0)
        try:
            from ..execution.mt5 import bridge_get
            q = bridge_get("/quote?market=XAUUSD", timeout=8) or {}
            t = float(q.get("time") or 0)
            if t > 0:
                off = round((t - now) / 1800.0) * 0.5     # nearest 0.5 h
                if 0 < abs(off) < 14:
                    self._tz_off, self._tz_off_ts = off, now
                    return off
        except Exception:
            pass
        return getattr(self, "_tz_off", 2.0)

    def _log(self, message: str, kind: str = "INFO", market: Optional[str] = None):
        store = get_store()
        store.create("agent_activity", {
            "userId": None, "kind": kind, "message": message, "market": market,
        })

    def analyze_manual(self, user_id: str, market: str, timeframe: str) -> dict:
        """POST /signals/analyze - honest result even when nothing qualifies."""
        store = get_store()
        df = self.provider.get_candles(market, timeframe, limit=1600)
        if df is None or len(df) < 300:
            return {"qualified": False,
                    "message": "Market data unavailable. Signal generation paused."}
        session = session_of(pd.Timestamp(df.index[-1]).hour)
        higher = self.provider.higher_frames(market, timeframe)
        results = []
        for sid, strategy in all_strategies().items():
            sdoc = store.list("strategies", filters={"id": sid}, limit=1)
            if sdoc and sdoc[0].get("status") != "ACTIVE":
                continue
            if sdoc and not strategy_sessions_allowed(sdoc[0], session):
                continue    # P7: per-strategy session gate (audited config)
            cand = strategy.detect_signal(df, market, timeframe,
                                          params=active_params(sid),
                                          higher_frames=higher,
                                          score_context={"session": session})
            if cand is not None:
                cand = _contract_check(cand, strategy)
            results.append({
                "strategy_id": sid, "strategy_name": strategy.short_name,
                "qualified": cand is not None,
                "candidate": cand.__dict__ if cand else None,
            })
        if not any(r["qualified"] for r in results):
            return {"qualified": False,
                    "message": "No qualifying setup. Capital protected.", "strategies": results}
        return {"qualified": True, "strategies": results}
