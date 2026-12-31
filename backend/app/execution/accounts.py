"""Multi-account runtime: LILFISH + PROP_PASS (owner package 2026-12-31).

The owner's dual-account package runs SEPARATE accounts simultaneously, each
with its own risk engine, its own persistent state files, and its own trade
manager instance:

  LILFISH    Aqua Funded $5K 2-Step Pro live (trailing floor, cushion sizing)
  PROP_PASS  Blue Guardian $5K Standard 2-Step (challenge -> auto-Lilfish
             when funded; PROP_PASS_AQUA variant is shipped disabled)

Source of truth is config/account_profiles.yaml (reloaded automatically when
the file changes on disk - engines rebuild; floors/phases survive because the
engines persist their own state to /var/lib/forexmind/state).

Owner contract (PASTE_TO_AGENT.md):
  * every 5-15s per enabled account: engine.on_tick_or_bar(), trade-manager
    step, check_floating_guard() with immediate flatten on EMERGENCY_FLATTEN
  * LILFISH risk inputs via build_account_state(); every closed trade reported
    exactly once via record_closed_trade()
  * US100 is the broker cash CFD (NAS100/USTEC), never QQQ
  * daily resets: 00:00 UTC for Aqua (updates the trailing floor),
    17:00 America/New_York for Blue Guardian
  * start record_only; order routing gated on run_startup_self_check() = 0
    errors (fail-closed)

Nothing here ever places an order outside the engines: sizing comes ONLY from
LilfishRiskEngine/PropPassRiskEngine.evaluate_entry() - the legacy percent
sizing path never sees a package strategy.
"""
from __future__ import annotations

import json
import logging
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from ..config import settings
from .mt5 import bridge_get, bridge_post
from .trade_manager import ManagedTrade, Quote, TradeManager
from ..risk.lot_sizing import DEFAULT_SYMBOL_SPECS, SymbolSpec
from ..risk.strategy_rules import PACKAGE_STRATEGY_RULES, package_rule
from ..risk.profile_loader import load_account_profiles
from ..risk.risk_engine_lilfish import (
    LilfishRiskEngine,
    OpenOrderRisk,
)
from ..risk.risk_engine_prop import (
    PropOpenPosition,
    PropPassRiskEngine,
    PropPhaseState,
)

log = logging.getLogger("fxm.accounts")

REPO_BACKEND_DIR = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG_PATH = REPO_BACKEND_DIR / "config" / "account_profiles.yaml"

PARTIAL_GROUPS: Dict[str, List[Dict[str, Any]]] = {
    # R16: 1/3 at TP1, 1/3 at TP2, 1/3 at TP3 + BE at entry after TP1
    "strategy_r16_gold_choch_30m": [
        {"name": "tp1", "fraction": 1.0 / 3.0, "leg": 0, "move_be": True, "be_lock_r": 0.0},
        {"name": "tp2", "fraction": 1.0 / 3.0, "leg": 1, "move_be": False},
        {"name": "tp3", "fraction": 1.0, "leg": 2, "move_be": False},
    ],
    # R3-TSMOM: 50% at 1R + BE, the rest runs to 3R
    "strategy_r3_tsmom_h1_limit_v2": [
        {"name": "tp1", "fraction": 0.5, "leg": 0, "move_be": True, "be_lock_r": 0.0},
        {"name": "tp2", "fraction": 1.0, "leg": 1, "move_be": False},
    ],
}
NO_BROKER_TP = {
    # the trade manager owns the exit ladder - a broker TP would close the
    # FULL position at TP1 and kill the partial plan
    "strategy_r16_gold_choch_30m",
    "strategy_r3_tsmom_h1_limit_v2",
    "strategy_r3_rsi2_daily_v2",     # signal / max-hold exits only
    "strategy_us100_aplus_morning_k17",  # EOD runner (no TP by design)
}
RSI2_EXIT_STRATEGY = "strategy_r3_rsi2_daily_v2"

_SELFCHECK_TTL_SEC = 900          # re-run the full self-check every 15 min
_SPEC_TTL_SEC = 300               # symbol spec cache


# ---------------------------------------------------------------------------
# configuration loading (auto-reload on file change)
# ---------------------------------------------------------------------------
class _ConfigState:
    path: Optional[Path] = None
    mtime: float = 0.0
    raw: Dict[str, Any] = {}
    loaded_at: float = 0.0


_CONF = _ConfigState()


def config_path() -> Path:
    env = os.environ.get("FXM_ACCOUNT_PROFILES")
    return Path(env) if env else DEFAULT_CONFIG_PATH


def _rewrite_state_path(p: str) -> str:
    """Honor FXM_STATE_DIR (tests/local) over the yaml's /var/lib path."""
    override = os.environ.get("FXM_STATE_DIR")
    if not override or not p:
        return p
    return str(Path(override) / Path(p).name)


def load_profiles(force: bool = False) -> Dict[str, Any]:
    """Load (and cache) account_profiles.yaml; reload when the file changes."""
    path = config_path()
    try:
        mt = path.stat().st_mtime
    except OSError:
        return _CONF.raw
    if not force and _CONF.raw and _CONF.path == path and mt == _CONF.mtime:
        return _CONF.raw
    cfg = load_account_profiles(path)
    cfg = cfg if isinstance(cfg, dict) else {}
    state_dir = _rewrite_state_path(str(cfg.get("state_dir") or "/var/lib/forexmind/state"))
    cfg["state_dir"] = state_dir
    for name, acct in (cfg.get("accounts") or {}).items():
        for key in ("risk_state_file", "trade_manager_state_file", "phase_state_file"):
            if acct.get(key):
                acct[key] = _rewrite_state_path(str(acct[key]))
    _CONF.path, _CONF.mtime, _CONF.raw, _CONF.loaded_at = path, mt, cfg, time.time()
    log.info("account profiles loaded: %s (%s)", path,
             ", ".join(f"{n}={'on' if a.get('enabled') else 'off'}"
                       for n, a in (cfg.get("accounts") or {}).items()))
    return cfg


# ---------------------------------------------------------------------------
# broker adapter (the package's BrokerAdapter protocol over the MT5 bridge)
# ---------------------------------------------------------------------------
class BridgeBroker:
    """Implements the package's BrokerAdapter protocol for one account.

    account_id is the profile name (LILFISH / PROP_PASS_AQUA). ALL calls go
    through the runtime's OWN bridge (bridge_url/bridge_token profile keys,
    slot-1 global fallback) - with two terminals the wrong-terminal send is
    the worst possible failure, so the runtime reference is captured at
    construction and every primitive routes via it."""

    def __init__(self, runtime: "AccountRuntime") -> None:
        self.rt = runtime

    def modify_sl(self, account_id: str, ticket: str, new_sl: float) -> bool:
        res = self.rt.bpost("/modify_sl", {"ticket": int(ticket), "sl": float(new_sl)},
                            timeout=15)
        return bool((res or {}).get("ok"))

    def close_position(self, account_id: str, ticket: str,
                       lots: Optional[float] = None, reason: str = "") -> bool:
        payload: Dict[str, Any] = {"ticket": int(ticket)}
        if lots:
            payload["volume"] = float(lots)
        res = self.rt.bpost("/close", payload, timeout=15)
        return bool((res or {}).get("ok"))

    def cancel_pending(self, account_id: str, ticket: str, reason: str = "") -> bool:
        res = self.rt.bpost("/cancel_order", {"ticket": int(ticket)}, timeout=15)
        return bool((res or {}).get("ok"))


# ---------------------------------------------------------------------------
# per-account runtime
# ---------------------------------------------------------------------------
class AccountRuntime:
    def __init__(self, name: str, acct: Dict[str, Any]) -> None:
        self.name = name
        self.acct = acct
        self.enabled = bool(acct.get("enabled", True))
        self.mode = str(acct.get("execution_mode") or "record_only")
        self.kind = "lilfish" if (acct.get("risk_engine") or "LilfishRiskEngine") == "LilfishRiskEngine" else "prop"
        self.markets: List[str] = list(acct.get("markets") or [])
        # per-account bridge (slot 2+ for the second terminal): profile keys
        # bridge_url + bridge_token; unset = the slot-1 global bridge
        self.bridge_url = str(acct.get("bridge_url") or "").strip() or None
        self.bridge_token = str(acct.get("bridge_token") or "").strip() or None
        self.expected_login = str(acct.get("broker_login") or "").strip()
        self.broker = BridgeBroker(self)
        self.tm = TradeManager(self.broker,
                               acct.get("trade_manager_state_file")
                               or f"tm_{name.lower()}.json",
                               alert_fn=_telegram_alert)
        self.engine: Any = None
        self._specs: Dict[str, SymbolSpec] = {}
        self._spec_ts: float = 0.0
        self._last_open_tickets: Dict[str, float] = {}   # ticket -> snapshot profit
        self._last_quote_ts: Dict[str, float] = {}       # market -> ts of last live quote
        self._last_alert_ts: Dict[str, float] = {}       # alert key -> ts (throttle)
        self._last_summary_key: Optional[str] = None     # daily summary marker
        self.last_equity: Optional[float] = None
        # circuit breaker: a DEAD per-account bridge (slot-2 not installed yet)
        # must not eat 8-15s timeouts on every 10s tick - fast-fail for 60s,
        # then one re-probe
        self._bridge_down_until: float = 0.0
        # per-day counters (reset at the account's daily summary)
        self.counters: Dict[str, Any] = {"signals": 0, "placed": 0,
                                         "risk_skips": {}, "broker_rejects": [],
                                         "login_blocks": 0, "closes": 0}
        self.provisioned: Optional[Dict[str, Any]] = None
        if self.kind == "lilfish":
            self.engine = LilfishRiskEngine.from_account_profile(name, acct)
        else:
            self.engine = PropPassRiskEngine.from_account_profile(name, acct)

    # ---------------- per-account bridge (slot 2 support) ----------------
    def bget(self, path: str, timeout: int = 8) -> Optional[dict]:
        if self.bridge_url:
            from ..execution.mt5 import exec_hard_off
            if exec_hard_off():
                return None
            if time.time() < self._bridge_down_until:
                return None          # breaker open - fast-fail
            try:
                import requests as _rq
                r = _rq.get(f"{self.bridge_url}{path}",
                            headers={"X-Bridge-Token": self.bridge_token or ""},
                            timeout=timeout)
                self._bridge_down_until = 0.0
                return r.json() if r.status_code == 200 else None
            except Exception:
                self._bridge_down_until = time.time() + 60.0
                return None
        return bridge_get(path, timeout=timeout)

    def bpost(self, path: str, payload: dict, timeout: int = 15) -> Optional[dict]:
        if self.bridge_url:
            from ..execution.mt5 import exec_hard_off
            if exec_hard_off():
                return {"error": "execution disabled (kill switch)"}
            if time.time() < self._bridge_down_until:
                return {"error": "bridge down (circuit breaker open)"}
            try:
                import requests as _rq
                r = _rq.post(f"{self.bridge_url}{path}",
                             headers={"X-Bridge-Token": self.bridge_token or "",
                                      "Content-Type": "application/json"},
                             json=payload, timeout=timeout)
                self._bridge_down_until = 0.0
                try:
                    body = r.json()
                except Exception:
                    body = {}
                body.setdefault("http_status", r.status_code)
                return body if isinstance(body, dict) else {"error": "bad bridge body"}
            except Exception as exc:
                self._bridge_down_until = time.time() + 60.0
                return {"error": f"bridge unreachable: {type(exc).__name__}"}
        return bridge_post(path, payload, timeout=timeout)

    # ---------------- identity / provisioning ----------------
    def active_strategy_ids(self) -> List[str]:
        try:
            return list(self.engine.active_strategy_ids(self.acct))
        except Exception:
            sids = list(self.acct.get("strategy_ids") or [])
            for k in ("challenge_strategy_ids", "funded_strategy_ids"):
                for x in self.acct.get(k) or []:
                    if x not in sids:
                        sids.append(x)
            return sids

    def owns_strategy(self, strategy_id: str) -> bool:
        return strategy_id in self.active_strategy_ids()

    def min_hold_seconds(self) -> int:
        try:
            return int(getattr(self.engine, "min_hold_seconds", 0) or 0)
        except Exception:
            return 0

    def resolve_broker_account(self) -> Optional[Dict[str, Any]]:
        """Find this profile's trading_accounts row (its own broker login).

        `broker_login` in the profile is authoritative (required once a firm
        has more than one active row - e.g. the Aqua live account AND an Aqua
        challenge account would otherwise be ambiguous -> refuse, never
        guess)."""
        if self._account_row_checked_at and time.time() - self._account_row_checked_at < 120:
            return self.provisioned
        self._account_row_checked_at = time.time()
        try:
            from ..db.store import get_store
            rows = get_store().list("trading_accounts",
                                    filters={"userId": settings.owner_user_id}, limit=10)
        except Exception:
            rows = []
        want_broker = str(self.acct.get("broker") or "").lower()
        want_login = str(self.acct.get("broker_login") or "").strip()
        active = [r for r in rows or []
                  if str(r.get("broker") or "").lower() == want_broker
                  and r.get("is_active") and r.get("mode") != "signals_only"]
        row = None
        if want_login:
            for r in active:
                if str(r.get("login") or "").strip() == want_login:
                    row = r
                    break
        elif len(active) == 1:
            row = active[0]
        elif len(active) > 1:
            log.error("[%s] %d active %s rows and no broker_login set in the "
                      "profile - refusing to guess (set accounts.%s.broker_login)",
                      self.name, len(active), want_broker, self.name)
        self.provisioned = row
        return row

    _account_row_checked_at: float = 0.0

    # ---------------- broker snapshots ----------------
    def account_snapshot(self) -> Optional[Dict[str, Any]]:
        """Live account + terminal state from the account's own bridge.

        /health carries BOTH the terminal state (connected, trade_allowed =
        Algo Trading ON) and the account snapshot (login, balance, equity)."""
        try:
            snap = self.bget("/health", timeout=8) or {}
            acct = snap.get("account") or {}
            term = snap.get("terminal") or {}
            bal = float(acct.get("balance") or 0.0)
            eq = float(acct.get("equity") or 0.0)
            if bal > 0 and eq > 0:
                self.last_equity = eq
                return {"balance": bal, "equity": eq,
                        "login": str(acct.get("login") or ""),
                        "server": str(acct.get("server") or ""),
                        "connected": bool(term.get("connected")),
                        "trade_allowed": term.get("trade_allowed"),
                        "bridge_up": True}
        except Exception:
            pass
        try:
            snap = self.bget("/account", timeout=8) or {}
            bal = float(snap.get("balance") or 0.0)
            eq = float(snap.get("equity") or 0.0)
            if bal > 0 and eq > 0:
                self.last_equity = eq
                return {"balance": bal, "equity": eq,
                        "login": str(snap.get("login") or ""),
                        "server": str(snap.get("server") or ""),
                        "connected": None, "trade_allowed": None,
                        "bridge_up": True}
        except Exception:
            pass
        return None

    def verified_terminal_login(self, snap: Optional[Dict[str, Any]] = None) -> Tuple[bool, str]:
        """(ok, reason): the TERMINAL's real login must equal the profile's
        broker_login. Unset broker_login or a mismatch = refuse, never guess
        (owner STOP check 2026-12-31: the row said 963812 while the terminal
        was actually logged into the 999686 test account)."""
        if not self.expected_login:
            return False, (f"accounts.{self.name}.broker_login is unset in "
                           "account_profiles.yaml - terminal login cannot be verified")
        snap = snap if snap is not None else self.account_snapshot()
        if snap is None:
            return False, f"bridge for {self.name} unreachable - terminal login unverifiable"
        actual = str(snap.get("login") or "")
        if actual != self.expected_login:
            return False, (f"MT5 terminal is logged into {actual or 'UNKNOWN'}, "
                           f"but {self.name} expects {self.expected_login} "
                           "(relogin the terminal or fix the profile)")
        return True, ""

    def heartbeat(self) -> Dict[str, Any]:
        """Per-account health (owner brief: every minute). Any False -> alert.
        ONE snapshot per pass (verified_terminal_login reuses it)."""
        hb: Dict[str, Any] = {"account": self.name, "mode": self.mode}
        snap = self.account_snapshot()
        hb["bridge_up"] = bool(snap and snap.get("bridge_up"))
        hb["terminal_connected"] = bool(snap and snap.get("connected"))
        hb["trade_allowed"] = (None if snap is None else snap.get("trade_allowed"))
        ok_login, why_login = self.verified_terminal_login(snap)
        hb["login_ok"] = ok_login
        hb["login_detail"] = why_login
        now = time.time()
        hb["feed_fresh"] = {
            m: (now - ts) < 900 for m, ts in self._last_quote_ts.items()}
        sc = self_check_status()
        hb["self_check_ok"] = sc.get("ok")
        hb["equity"] = self.last_equity
        hb["floor"] = _floor_snapshot(self)
        hb["counters"] = {
            "signals": self.counters["signals"],
            "placed": self.counters["placed"],
            "risk_skips": dict(self.counters["risk_skips"]),
            "broker_rejects": len(self.counters["broker_rejects"]),
            "login_blocks": self.counters["login_blocks"],
        }
        return hb

    def monitor_alerts(self, hb: Dict[str, Any]) -> List[str]:
        """Telegram-alert heartbeat failures (throttled: 1 per 15 min per key)."""
        checks = [
            ("bridge_up", not hb.get("bridge_up"),
             "bridge is DOWN (unreachable)"),
            ("terminal_connected", hb.get("terminal_connected") is False,
             "MT5 terminal is DISCONNECTED"),
            ("trade_allowed", hb.get("trade_allowed") is False,
             "Algo Trading is OFF in the terminal (trade_allowed=false)"),
            ("login_ok", not hb.get("login_ok"), hb.get("login_detail") or "login guard failed"),
            ("self_check", hb.get("self_check_ok") is False,
             "startup self-check has ERRORS"),
        ]
        fired: List[str] = []
        now = time.time()
        for key, bad, msg in checks:
            if not bad:
                continue
            last = float(self._last_alert_ts.get(key, 0.0))
            if now - last < 900:
                continue
            self._last_alert_ts[key] = now
            fired.append(key)
            _monitor_alert(self.name, key, msg)
        return fired

    def spec_for(self, market: str) -> SymbolSpec:
        """Live broker spec per broker (tick/contract/min lot), 5-min cache,
        package DEFAULT_SYMBOL_SPECS as the honest fallback."""
        now = time.time()
        m = market.upper()
        if m in self._specs and now - self._spec_ts < _SPEC_TTL_SEC:
            return self._specs[m]
        self._spec_ts = now
        try:
            info = self.bget(f"/symbol_info?market={m}", timeout=8) or {}
            if info.get("trade_tick_value") and info.get("trade_tick_size"):
                spec = SymbolSpec(
                    symbol=m,
                    broker_symbol=str(info.get("symbol") or m),
                    tick_size=float(info["trade_tick_size"]),
                    tick_value=float(info["trade_tick_value"]),
                    contract_size=float(info.get("trade_contract_size") or 1.0),
                    lot_min=float(info.get("volume_min") or 0.01),
                    lot_max=float(info.get("volume_max") or 100.0),
                    lot_step=float(info.get("volume_step") or 0.01),
                    stops_level_px=float(info.get("stops_level") or 0) *
                    (float(info["trade_tick_size"]) or 1.0),
                    leverage=float(info.get("leverage") or 100.0),
                )
                # US100 must be the broker cash CFD - never an ETF proxy
                if m == "US100" and spec.broker_symbol.upper() in ("QQQ", "TQQQ", "SQQQ"):
                    log.error("US100 maps to forbidden proxy %s - refusing spec", spec.broker_symbol)
                else:
                    self._specs[m] = spec
                    return spec
        except Exception:
            pass
        base = DEFAULT_SYMBOL_SPECS.get(m)
        if base is not None:          # package fallback specs (Aqua-verified)
            self._specs[m] = base
            return self._specs[m]
        raise KeyError(f"no symbol spec available for {m}")

    def open_order_risk(self) -> Tuple[List[OpenOrderRisk], List[Dict[str, Any]]]:
        """(engine-facing risk rows, raw rows for the prop engine) from the
        bridge positions/orders + the trade manager's own risk records."""
        lil: List[OpenOrderRisk] = []
        prop: List[PropOpenPosition] = []
        try:
            positions = list((self.bget("/positions", timeout=8) or {}).get("positions") or [])
            orders = list((self.bget("/orders", timeout=8) or {}).get("orders") or [])
        except Exception:
            positions, orders = [], []
        rows: List[Tuple[str, str, str, Optional[float], float, float, bool, float]] = []
        for p in positions:
            t = str(p.get("ticket") or "")
            rows.append((t, str(p.get("symbol") or ""), str(p.get("comment") or ""),
                         _px(p.get("sl")), float(p.get("volume") or 0),
                         float(p.get("profit") or 0.0), False,
                         float(p.get("price_current") or p.get("price_open") or 0)))
        for o in orders:
            t = str(o.get("ticket") or "")
            rows.append((t, str(o.get("symbol") or ""), str(o.get("comment") or ""),
                         _px(o.get("sl")), float(o.get("volume_current") or o.get("volume") or 0),
                         0.0, True, float(o.get("price_open") or 0)))
        for ticket, symbol, comment, sl, lots, profit, is_pending, px in rows:
            sid = self._strategy_for_ticket(ticket, comment, symbol)
            risk_usd = self._risk_usd_for(ticket, symbol, sl, lots, px)
            margin = _margin_for(symbol, lots, px)
            lil.append(OpenOrderRisk(symbol=symbol.upper(), strategy_id=sid,
                                     risk_usd=risk_usd, floating_pnl_usd=profit,
                                     is_pending=is_pending))
            prop.append(PropOpenPosition(symbol=symbol.upper(), strategy_id=sid,
                                         risk_usd=risk_usd, used_margin_usd=margin,
                                         floating_pnl_usd=profit, is_pending=is_pending))
        return lil, prop

    def _strategy_for_ticket(self, ticket: str, comment: str, symbol: str) -> str:
        t = self.tm.trades.get(ticket)
        if t is not None:
            return t.strategy_id
        c = str(comment or "")
        for sid in self.active_strategy_ids():
            if sid in c:
                return sid
        return "manual_or_unknown"

    def _risk_usd_for(self, ticket: str, symbol: str, sl: Optional[float], lots: float,
                      px: float = 0.0) -> float:
        """Initial risk-to-stop of an open/pending row. TM-managed tickets use
        their placement record; foreign rows are estimated from the SL (0 when
        no SL - the engine's caps then treat them conservatively via float P/L)."""
        t = self.tm.trades.get(ticket)
        if t is not None and t.initial_risk_px > 0 and lots > 0:
            try:
                spec = self.spec_for(symbol)
                return abs(t.entry_price - t.sl) / spec.tick_size * spec.tick_value * t.lots_initial
            except Exception:
                pass
        try:
            if sl and lots > 0:
                ref = px
                if not ref:
                    info = self.bget(f"/quote?market={symbol.upper()}", timeout=6) or {}
                    ref = float(info.get("bid") or info.get("ask") or 0)
                if ref:
                    spec = self.spec_for(symbol)
                    return abs(ref - sl) / spec.tick_size * spec.tick_value * lots
        except Exception:
            pass
        return 0.0

    # ---------------- floating guard + flatten ----------------
    def floating_guard(self, balance: float, equity: float,
                       lil_rows: List[OpenOrderRisk],
                       prop_rows: List[PropOpenPosition]) -> Tuple[str, str, float]:
        if self.kind == "lilfish":
            state = self.engine.build_account_state(
                balance=balance, equity=equity, open_orders=tuple(lil_rows),
                trades_today_by_symbol=self.trades_today_by_symbol())
            g = self.engine.check_floating_guard(state)
        else:
            g = self.engine.check_floating_guard(balance, equity, tuple(prop_rows))
        return str(g.action), str(g.reason or ""), float(g.floating_loss_usd or 0.0)

    def flatten_all(self, reason: str, now: datetime) -> List[str]:
        """EMERGENCY_FLATTEN: the trade manager's own rows + ANY foreign
        position/pending on this broker login. Never leaves anything open."""
        actions = list(self.tm.emergency_flatten_account(self.name, reason, now))
        try:
            positions = list((self.bget("/positions", timeout=8) or {}).get("positions") or [])
            orders = list((self.bget("/orders", timeout=8) or {}).get("orders") or [])
        except Exception:
            positions, orders = [], []
        for p in positions:
            t = str(p.get("ticket") or "")
            try:
                if self.bpost("/close", {"ticket": int(t)}, timeout=15):
                    actions.append(f"closed_foreign:{t}")
            except Exception:
                pass
        for o in orders:
            t = str(o.get("ticket") or "")
            try:
                if self.bpost("/cancel_order", {"ticket": int(t)}, timeout=15):
                    actions.append(f"cancelled_foreign:{t}")
            except Exception:
                pass
        return actions

    def trades_today_by_symbol(self) -> Dict[str, int]:
        """FILLED trades per symbol today (UTC) from the manager's records."""
        out: Dict[str, int] = {}
        today = datetime.now(timezone.utc).date()
        for t in self.tm.trades.values():
            if t.status == "CANCELLED" or not t.filled_at_utc:
                continue
            try:
                if datetime.fromisoformat(t.filled_at_utc).date() == today:
                    out[t.symbol.upper()] = out.get(t.symbol.upper(), 0) + 1
            except Exception:
                pass
        return out

    # ---------------- closed-trade reporting (once per trade) ----------------
    def report_closed_trades(self, now: datetime) -> List[str]:
        """Detect tickets that vanished from the broker since the last tick and
        report each one ONCE to the engine (record_closed_trade)."""
        try:
            positions = list((self.bget("/positions", timeout=8) or {}).get("positions") or [])
        except Exception:
            return []
        prev = dict(self._last_open_tickets)
        live = {str(p.get("ticket") or ""): float(p.get("profit") or 0.0)
                for p in positions}
        reported: List[str] = []
        for ticket, last_profit in prev.items():
            if ticket in live:
                continue
            t = self.tm.trades.get(ticket)
            pnl = self._closed_pnl(ticket, t, now, float(last_profit or 0.0))
            if self.kind == "lilfish":
                try:
                    self.engine.record_closed_trade(pnl)
                except Exception as exc:
                    log.warning("[%s] record_closed_trade(%s) failed: %s", self.name, ticket, exc)
                    continue
            else:
                try:
                    bal = float((self.bget("/account", timeout=6) or {}).get("balance") or 0.0)
                    self.engine.record_closed_trade(pnl, bal, now)
                except Exception as exc:
                    log.warning("[%s] prop record_closed_trade(%s) failed: %s", self.name, ticket, exc)
                    continue
            reported.append(f"{ticket}:{pnl:+.2f}")
            self._alert_close(ticket, t, pnl)
        self._last_open_tickets = dict(live)
        return reported

    def _closed_pnl(self, ticket: str, t: Optional[ManagedTrade], now: datetime,
                    last_seen_profit: float = 0.0) -> float:
        """Net closed P/L from the broker's deal history for one ticket."""
        since = (now - timedelta(hours=48)).strftime("%Y-%m-%dT%H:%M:%SZ")
        try:
            deals = self.bget(f"/deals?since={since}", timeout=8) or {}
            items = deals.get("deals") or deals.get("items") or []
            pnl = 0.0
            hit = False
            for d in items:
                pid = str(d.get("position_id") or d.get("position") or "")
                if pid and pid == str(ticket):
                    pnl += float(d.get("profit") or 0.0) + float(d.get("swap") or 0.0) \
                        + float(d.get("commission") or 0.0)
                    hit = True
            if hit:
                return round(pnl, 2)
        except Exception:
            pass
        # fallback: the last seen floating P/L (honest approximation, logged)
        log.warning("[%s] no deal history for closed ticket %s - using last seen P/L %.2f",
                    self.name, ticket, last_seen_profit)
        return round(last_seen_profit, 2)

    def _alert_close(self, ticket: str, t: Optional[ManagedTrade], pnl: float) -> None:
        try:
            from ..notifications.service import notify
            label = f"{t.symbol} {t.direction}" if t is not None else f"#{ticket}"
            notify(settings.owner_user_id, "TRADE_CLOSED",
                   f"[{self.name}] {label} closed",
                   f"Account: {self.name} (login {self.expected_login or 'n/a'})\n"
                   f"ticket #{ticket}\nNet P/L: {pnl:+,.2f} USD",
                   signal_id=(t.signal_id if t is not None else None))
        except Exception:
            pass


def _px(v: Any) -> Optional[float]:
    try:
        f = float(v or 0)
        return f if f > 0 else None
    except (TypeError, ValueError):
        return None


def _margin_for(symbol: str, lots: float, price: float = 0.0) -> float:
    """Conservative notional/leverage margin estimate in USD (0 when the price
    is unknown - only the prop engine's margin cap consumes this)."""
    base = DEFAULT_SYMBOL_SPECS.get(symbol.upper())
    if not base or lots <= 0 or price <= 0:
        return 0.0
    try:
        contract = float(base.get("contract_size") or 1.0)
        lev = float(base.get("leverage") or 50.0)
        if lev <= 0:
            return 0.0
        return lots * contract * price / lev
    except Exception:
        return 0.0


def _telegram_alert(level: str, msg: str) -> None:
    """The package trade manager's alert hook -> Telegram for WARN/CRITICAL."""
    try:
        if level.upper() in ("WARN", "ERROR", "CRITICAL"):
            from ..notifications.service import notify
            notify(settings.owner_user_id, "TRADE_MANAGER",
                   f"Trade manager {level}", msg)
    except Exception:
        pass


def _monitor_alert(account: str, key: str, msg: str) -> None:
    """Heartbeat failure alert (throttled upstream by monitor_alerts)."""
    try:
        from ..notifications.service import notify
        notify(settings.owner_user_id, "ACCOUNT_MONITOR",
               f"⚠️ {account}: {key} check FAILED",
               f"{account} heartbeat: {msg}")
    except Exception:
        pass


def _broker_reject_alert(rt: "AccountRuntime", stage: str, symbol: str,
                         res: Optional[dict], what: str = "") -> None:
    """BROKER REJECT (technical failure - target ZERO): immediate Telegram
    with the retcode, symbol and what was auto-fixed. Distinct from RISK
    SKIPS, which are intentional engine behavior."""
    retcode = str((res or {}).get("retcode") or "unknown")
    comment = str((res or {}).get("comment") or (res or {}).get("error") or "")
    entry = {"stage": stage, "symbol": symbol, "retcode": retcode,
             "comment": comment, "at": datetime.now(timezone.utc).isoformat()}
    rt.counters["broker_rejects"].append(entry)
    try:
        from ..notifications.service import notify
        notify(settings.owner_user_id, "BROKER_REJECT",
               f"🚨 BROKER REJECT — {rt.name} {symbol}",
               f"{rt.name} | {stage} | {symbol}\n"
               f"retcode: {retcode}\n{comment}\n{what}".strip())
    except Exception:
        pass


# ---------------------------------------------------------------------------
# runtime registry (rebuilt automatically when the yaml changes)
# ---------------------------------------------------------------------------
_RUNTIMES: Dict[str, AccountRuntime] = {}
_RUNTIMES_MTIME: float = 0.0


def get_runtimes(force_reload: bool = False) -> Dict[str, AccountRuntime]:
    global _RUNTIMES, _RUNTIMES_MTIME
    cfg = load_profiles(force=force_reload)
    try:
        mt = config_path().stat().st_mtime
    except OSError:
        return _RUNTIMES
    if _RUNTIMES and mt == _RUNTIMES_MTIME and not force_reload:
        return _RUNTIMES
    _RUNTIMES_MTIME = mt
    fresh: Dict[str, AccountRuntime] = {}
    for name, acct in (cfg.get("accounts") or {}).items():
        try:
            fresh[name] = AccountRuntime(name, acct)
        except Exception as exc:
            log.error("account runtime %s failed to build: %s", name, exc)
    _RUNTIMES = fresh
    log.info("account runtimes: %s", {n: f"{r.kind}/{r.mode}/enabled={r.enabled}"
                                      for n, r in fresh.items()})
    reconcile_strategy_docs()
    return _RUNTIMES


def enabled_runtimes() -> List[AccountRuntime]:
    return [r for r in get_runtimes().values() if r.enabled]


def account_for_strategy(strategy_id: str) -> Optional[AccountRuntime]:
    for r in get_runtimes().values():
        if r.enabled and r.owns_strategy(strategy_id):
            return r
    return None


# ---------------------------------------------------------------------------
# strategy doc reconciliation (yaml is the control plane)
# ---------------------------------------------------------------------------
def reconcile_strategy_docs() -> None:
    """Enabled account -> its strategy docs ACTIVE with the account's mode
    (record_only | live). Disabled accounts keep their docs PAUSED. Runs at
    boot and on every config reload; respects an owner's manual PATCH by only
    moving docs whose status lags the config."""
    try:
        from ..db.store import get_store
        store = get_store()
        cfg = load_profiles()
        accounts = cfg.get("accounts") or {}
        active_map: Dict[str, Tuple[str, str]] = {}   # sid -> (mode, account)
        for name, acct in accounts.items():
            if not acct.get("enabled", True):
                continue
            mode = str(acct.get("execution_mode") or "record_only")
            for sid in (acct.get("strategy_ids") or []):
                active_map.setdefault(sid, (mode, name))
            stage = None
            try:
                rt = _RUNTIMES.get(name)
                stage = str(getattr(rt.engine.phase, "stage", "")) if rt is not None else None
            except Exception:
                stage = None
            if stage == "funded":
                for sid in (acct.get("funded_strategy_ids") or []):
                    active_map.setdefault(sid, (mode, name))
        for doc in store.list("strategies", limit=1000):
            sid = doc.get("id")
            if sid not in active_map:
                continue
            mode, acct_name = active_map[sid]
            # Bootstrap-only activation: a doc we have already reconciled
            # carries account_profile - its PAUSE is then a deliberate owner
            # action and is NEVER overridden here (same doctrine as
            # ensure_strategy_docs: PAUSED is always respected).
            if doc.get("account_profile"):
                continue
            patch: Dict[str, Any] = {
                "status": "ACTIVE",
                "execution": "record_only" if mode == "record_only" else "live",
                "account_profile": acct_name,
            }
            store.update("strategies", sid, patch)
            log.info("strategy doc %s bootstrapped from config: %s", sid, patch)
    except Exception as exc:
        log.warning("strategy doc reconciliation failed: %s", exc)


# ---------------------------------------------------------------------------
# startup self-check (gates order routing; 0 errors required for live)
# ---------------------------------------------------------------------------
_LAST_SELF_CHECK: Optional[Dict[str, Any]] = {"at": 0.0, "ok": None, "report": None}


def run_self_check(force: bool = False) -> Dict[str, Any]:
    """run_startup_self_check() over the live config + live broker specs."""
    from .startup_self_check import run_startup_self_check as _run
    global _LAST_SELF_CHECK
    now = time.time()
    if not force and _LAST_SELF_CHECK["report"] is not None \
            and now - float(_LAST_SELF_CHECK["at"]) < _SELFCHECK_TTL_SEC:
        return _LAST_SELF_CHECK
    cfg = load_profiles(force=True)
    try:
        get_runtimes(force_reload=True)
    except Exception:
        pass
    from ..strategies import OWNER_STRATEGY_IDS
    specs: Dict[str, SymbolSpec] = {}
    for m in ("US100", "XAUUSD", "USDJPY", "BTCUSD", "EURUSD"):
        for rt in enabled_runtimes():
            try:
                specs[m] = rt.spec_for(m)
                break
            except Exception:
                continue
    state_dir = str(cfg.get("state_dir") or "/var/lib/forexmind/state")
    try:
        report = _run(cfg, sorted(OWNER_STRATEGY_IDS), specs, state_dir)
        ok = bool(report.ok)
        errors = [f"{c.name}: {c.detail}" for c in report.errors]
        warnings = [f"{c.name}: {c.detail}" for c in report.warnings]
    except Exception as exc:
        ok, errors, warnings = False, [f"self_check crashed: {exc}"], []
    _LAST_SELF_CHECK = {"at": now, "ok": ok, "report": {"ok": ok, "errors": errors,
                                                        "warnings": warnings}}
    log.info("[accounts] self-check: ok=%s errors=%s warnings=%s", ok, errors, warnings)
    return _LAST_SELF_CHECK


def self_check_status() -> Dict[str, Any]:
    if _LAST_SELF_CHECK["report"] is None:
        return {"ok": None, "errors": ["self-check has not run yet"], "warnings": []}
    return dict(_LAST_SELF_CHECK["report"])


# ---------------------------------------------------------------------------
# placement path (package strategies route HERE, never through legacy sizing)
# ---------------------------------------------------------------------------
def package_dispatch(signal: dict, user_id: str, store: Any) -> Optional[bool]:
    """Route a signal through its account's risk engine.

    Returns True when the signal was fully handled (placed or honestly
    skipped), None when the strategy is not a package strategy (caller falls
    through to the legacy path)."""
    sid = str(signal.get("strategy_id") or "")
    if sid not in PACKAGE_STRATEGY_RULES:
        return None
    market = str(signal.get("market") or "").upper()
    rt = account_for_strategy(sid)
    if rt is not None:
        rt.counters["signals"] += 1
    if rt is None:
        # package strategy owned by a DISABLED account (e.g. PROP_PASS_AQUA)
        store.update("signals", signal["id"], {
            "execution_status": "SKIPPED_ACCOUNT_DISABLED",
            "mt5_note": "No ENABLED account profile owns this strategy "
                        "(account_profiles.yaml)"})
        _skip_notify(signal, "account disabled", "no enabled account profile owns this strategy")
        return True

    mode = rt.mode
    if mode not in ("live", "record_only"):
        store.update("signals", signal["id"], {
            "execution_status": "SKIPPED_ACCOUNT_MODE",
            "mt5_note": f"invalid execution_mode {mode!r}"})
        return True
    if mode == "record_only":
        rk = rt.counters["risk_skips"]
        rk["RECORD_ONLY"] = rk.get("RECORD_ONLY", 0) + 1
        store.update("signals", signal["id"], {
            "execution_status": "SKIPPED_RECORD_ONLY",
            "mt5_note": f"Account {rt.name} is in record_only - signal recorded, "
                        "no order sent (startup self-check gate)"})
        log.info("[%s] %s %s recorded (record_only)", rt.name, sid, market)
        return True

    # live: the self-check gate is fail-closed
    sc = run_self_check()
    if not sc.get("ok"):
        store.update("signals", signal["id"], {
            "execution_status": "SKIPPED_SELF_CHECK_FAILED",
            "mt5_note": f"startup self-check errors: {sc.get('errors')}"})
        _skip_notify(signal, "self-check failed", "; ".join(sc.get("errors") or []))
        return True

    acct_row = rt.resolve_broker_account()
    if acct_row is None:
        store.update("signals", signal["id"], {
            "execution_status": "SKIPPED_NO_BROKER_ACCOUNT",
            "mt5_note": f"No active {rt.acct.get('broker')} trading account row "
                        "is provisioned for this profile"})
        _skip_notify(signal, "broker account missing",
                     f"provision the {rt.acct.get('broker')} login, then set "
                     f"accounts.{rt.name} execution_mode in account_profiles.yaml")
        return True

    # TERMINAL-LOGIN GUARD (owner STOP check 2026-12-31): the row may SAY
    # 963812 while the MT5 terminal is actually logged into another account
    # (that is exactly what was found live). Verify the TERMINAL's login
    # against the profile's broker_login - fail-closed on any mismatch.
    _guard_snap = rt.account_snapshot()
    ok_login, why_login = rt.verified_terminal_login(_guard_snap)
    if not ok_login:
        rt.counters["login_blocks"] += 1
        status = ("SKIPPED_BROKER_LOGIN_UNSET"
                  if "unset" in why_login else "SKIPPED_BROKER_LOGIN_MISMATCH")
        store.update("signals", signal["id"], {
            "execution_status": status,
            "mt5_note": f"terminal-login guard: {why_login}"})
        _skip_notify(signal, "terminal-login guard", why_login)
        return True

    # ---- engine decision (the ONLY sizing authority) ----
    now = datetime.now(timezone.utc)
    snap = _guard_snap
    if snap is None:
        store.update("signals", signal["id"], {
            "execution_status": "SKIPPED_BRIDGE_UNAVAILABLE",
            "mt5_note": "bridge /account unavailable - fail-closed"})
        _skip_notify(signal, "bridge unavailable", "no live balance/equity snapshot")
        return True
    balance, equity = snap["balance"], snap["equity"]
    try:
        rt.engine.on_tick_or_bar(now, balance, equity)
    except Exception as exc:
        log.warning("[%s] on_tick_or_bar failed: %s", rt.name, exc)
    lil_rows, prop_rows = rt.open_order_risk()
    try:
        spec = rt.spec_for(market)
    except Exception as exc:
        store.update("signals", signal["id"], {
            "execution_status": "SKIPPED_NO_SYMBOL_SPEC",
            "mt5_note": f"no broker spec for {market}: {exc}"})
        _skip_notify(signal, "symbol spec missing", str(exc))
        return True

    entry = float(signal.get("entry") or 0)
    sl = float(signal.get("sl") or 0)
    meta = signal.get("metadata") or {}
    order_type = str(meta.get("order_type") or package_rule(sid).get("order_type") or "MARKET").upper()
    px = entry if order_type == "LIMIT" else _entry_for_market(signal, market)
    if not px or not sl:
        store.update("signals", signal["id"], {
            "execution_status": "SKIPPED_BAD_LEVELS",
            "mt5_note": f"entry={entry} sl={sl} unusable for {order_type}"})
        _skip_notify(signal, "bad levels", f"entry={entry} sl={sl}")
        return True

    if rt.kind == "lilfish":
        state = rt.engine.build_account_state(
            balance=balance, equity=equity, open_orders=tuple(lil_rows),
            trades_today_by_symbol=rt.trades_today_by_symbol())
        decision = rt.engine.evaluate_entry(state, market, sid, px, sl,
                                            str(signal.get("direction")), spec)
    else:
        decision = rt.engine.evaluate_entry(
            balance, equity, tuple(prop_rows), market, sid, px, sl,
            str(signal.get("direction")), spec,
            trades_today_by_symbol=rt.trades_today_by_symbol())
    if not getattr(decision, "allow", False):
        reason = str(getattr(decision, "reason", "engine_denied")).upper()
        rk = rt.counters["risk_skips"]
        rk[reason] = rk.get(reason, 0) + 1
        store.update("signals", signal["id"], {
            "execution_status": f"SKIPPED_RISK_{reason}",
            "risk_usd_at_signal": float(getattr(decision, "risk_usd", 0) or 0),
            "mt5_note": f"{rt.name} risk engine denied: {getattr(decision, 'reason', '')}"})
        _skip_notify(signal, f"risk engine: {getattr(decision, 'reason', '')}",
                     f"{rt.name} engine decision: {getattr(decision, 'reason', '')}")
        return True

    lots = float(decision.lots)
    eff_sl = float(decision.adjusted_sl or sl)

    # ---- DRY RUN: mt5.order_check on the EXACT hardened payload (no order
    # is sent). A non-zero verdict here is a BROKER REJECT (target zero):
    # alert immediately, fail-closed, never silently drop the signal.
    magic = int(acct_row.get("magic") or 20260914)
    sig_id = str(signal.get("id") or "")
    tps = [float(t) for t in (signal.get("tps") or []) if t]
    broker_tp = 0.0 if sid in NO_BROKER_TP else (tps[0] if tps else 0.0)
    chk = rt.bpost("/order_check", {
        "market": market, "direction": signal.get("direction"), "lots": lots,
        "sl": eff_sl, "tp": broker_tp, "magic": magic,
        "comment": sig_id,
        **({"limit_price": float(meta.get("limit_price") or entry)}
           if order_type == "LIMIT" else {})}, timeout=15) or {}
    _chk_rc = chk.get("retcode")
    if not chk.get("ok") or (_chk_rc is not None and int(_chk_rc) != 0):
        _broker_reject_alert(rt, f"order_check_{order_type.lower()}", market, chk,
                             "no order was sent (dry-run verdict failed)")
        store.update("signals", signal["id"], {
            "execution_status": "SKIPPED_ORDER_CHECK_FAILED",
            "mt5_note": f"{rt.name} order_check retcode "
                        f"{chk.get('retcode')}: {chk.get('comment')}"})
        return True

    # ---- place via the account's OWN bridge (3x fresh-price retries inside) ----
    if order_type == "LIMIT":
        limit_price = float(meta.get("limit_price") or entry)
        expires = str(meta.get("limit_expires_utc") or "")
        res = rt.bpost("/pending", {
            "signal_id": sig_id, "symbol": market,
            "direction": signal.get("direction"), "lots": lots,
            "limit_price": limit_price, "sl": eff_sl, "tp": broker_tp,
            "magic": magic}, timeout=15) or {}
    else:
        res = rt.bpost("/execute", {
            "signal_id": sig_id, "symbol": market,
            "direction": signal.get("direction"), "lots": lots,
            "sl": eff_sl, "tp": broker_tp, "magic": magic}, timeout=15) or {}
    if not res.get("ok"):
        _broker_reject_alert(rt, f"place_{order_type.lower()}", market, res,
                             "the bridge retried 3x on fresh prices before this")
        store.update("signals", signal["id"], {
            "execution_status": "EXEC_FAILED",
            "mt5_note": f"{rt.name} placement failed: "
                        f"{res.get('error') or res.get('detail') or 'bridge rejected'} "
                        f"(retcode {res.get('retcode') or 'n/a'})"})
        return True
    rt.counters["placed"] += 1

    ticket = str(res.get("ticket") or res.get("order_ticket") or "")
    fill = float(res.get("price") or (limit_price if order_type == "LIMIT" else px) or 0)
    trade = _managed_trade(rt, signal, sid, market, order_type, ticket,
                           fill, eff_sl, lots, decision, tps, now)
    if ticket:
        rt.tm.register_trade(trade)
        if order_type == "MARKET":
            rt.tm.on_order_filled(ticket, fill, lots, now)
    store.update("signals", signal["id"], {
        "execution_status": "PENDING_MANAGED" if order_type == "LIMIT" else "EXECUTED_MANAGED",
        "account_profile": rt.name,
        "risk_usd_at_signal": float(getattr(decision, "effective_risk_usd", 0) or 0),
        "size_multiplier": lots,
        "ticket": ticket,
        "managed": True,
        "mt5_note": f"{rt.name} engine: {getattr(decision, 'effective_risk_usd', 0):.2f} USD risk, "
                    f"{lots} lots, SL {eff_sl} (engine-sized)"})
    try:
        from ..notifications.fmt import ctx_line
        from ..notifications.service import notify
        notify(user_id, "ENTRY", f"[{rt.name}] {market} {signal.get('direction')} "
               f"{'LIMIT placed' if order_type == 'LIMIT' else 'EXECUTED'}",
               f"Account: {rt.name} (login {rt.expected_login or 'n/a'})\n"
               f"{ctx_line(signal)}\n{rt.name} risk engine: "
               f"{getattr(decision, 'effective_risk_usd', 0):,.2f} USD risk, {lots} lots, "
               f"SL {eff_sl}.", signal_id=sig_id)
    except Exception:
        pass
    log.info("[%s] placed %s %s %s lots=%s sl=%s ticket=%s",
             rt.name, order_type, market, signal.get("direction"), lots, eff_sl, ticket)
    return True


def _entry_for_market(signal: dict, market: str) -> float:
    """Market orders execute at the live price - re-anchor to the quote."""
    try:
        q = bridge_get(f"/quote?market={market}", timeout=6) or {}
        bid, ask = float(q.get("bid") or 0), float(q.get("ask") or 0)
        if bid > 0 and ask > 0:
            return ask if str(signal.get("direction")) == "BUY" else bid
    except Exception:
        pass
    return float(signal.get("entry") or 0)


def _managed_trade(rt: AccountRuntime, signal: dict, sid: str, market: str,
                   order_type: str, ticket: str, fill: float, sl: float,
                   lots: float, decision: Any, tps: List[float],
                   now: datetime) -> ManagedTrade:
    rule = package_rule(sid)
    meta = signal.get("metadata") or {}
    initial_risk_px = abs(fill - sl)
    legs: List[Dict[str, Any]] = []
    for spec in PARTIAL_GROUPS.get(sid, []):
        idx = int(spec["leg"])
        if idx >= len(tps):
            break
        leg = {"name": spec["name"], "price": tps[idx],
               "fraction": float(spec["fraction"]), "done": False}
        if spec.get("move_be"):
            leg["move_be"] = True
            leg["be_lock_r"] = float(spec.get("be_lock_r") or 0.0)
        legs.append(leg)
    be_tr = rule.get("be_trigger_r")
    flat = meta.get("flat_time_utc")
    return ManagedTrade(
        signal_id=str(signal.get("id") or ""),
        account_id=rt.name,
        strategy_id=sid,
        symbol=market.upper(),
        direction=str(signal.get("direction") or "BUY").upper(),
        order_type=order_type,
        ticket=ticket,
        status="PENDING" if order_type == "LIMIT" else "OPEN",
        entry_price=fill,
        sl=sl,
        initial_risk_px=initial_risk_px,
        lots_initial=lots,
        lots_remaining=lots,
        created_at_utc=now.isoformat(),
        filled_at_utc=(now.isoformat() if order_type == "MARKET" else None),
        limit_expires_utc=(meta.get("limit_expires_utc") if order_type == "LIMIT" else None),
        cancel_if_sl_touched=bool(rule.get("cancel_if_sl_touched")),
        be_trigger_r=(float(be_tr) if be_tr is not None else None),
        be_lock_r=float(rule.get("be_lock_r") or 0.0),
        partial_tps=legs,
        flat_time_utc=(str(flat) if flat else None),
        max_hold_hours=(float(rule["max_hold_hours"])
                        if rule.get("max_hold_hours") is not None else None),
        max_hold_trading_days=(int(rule["max_hold_trading_days"])
                               if rule.get("max_hold_trading_days") is not None else None),
        friday_flat_utc_hour=(int(rule["friday_flat_utc_hour"])
                              if rule.get("friday_flat_utc_hour") is not None else None),
        rsi2_signal_exit=bool(rule.get("rsi2_signal_exit")),
        min_hold_seconds=rt.min_hold_seconds(),
    )


def _skip_notify(signal: dict, why: str, detail: str) -> None:
    """Standing hardening: EVERY skip reaches the owner (EXECUTION_SKIPPED)."""
    try:
        from ..notifications.fmt import ctx_line
        from ..notifications.service import notify
        notify(settings.owner_user_id, "EXECUTION_SKIPPED",
               f"⚠️ NOT EXECUTED - {signal.get('market')} {signal.get('direction')}",
               f"{ctx_line(signal)}\n{why}: {detail}",
               signal_id=str(signal.get("id") or ""))
    except Exception:
        pass


# ---------------------------------------------------------------------------
# the 5-15s tick (engine resets + floating guard + trade-manager step + closes)
# ---------------------------------------------------------------------------
_RSI2_CACHE: Dict[str, Tuple[float, bool]] = {}


def _rsi2_exit_symbols() -> Dict[str, bool]:
    """R3-RSI2 signal exit: latest D1 close > SMA5 on the strategy's markets."""
    out: Dict[str, bool] = {}
    rule = package_rule(RSI2_EXIT_STRATEGY)
    for market in rule.get("markets") or []:
        now = time.time()
        cached = _RSI2_CACHE.get(market)
        if cached and now - cached[0] < 600:
            out[market] = bool(cached[1])
            continue
        val = False
        try:
            from ..market_data.provider import get_provider
            df = get_provider().get_candles(market, "1D", limit=30)
            if df is not None and len(df) >= 6:
                sma5 = df["close"].rolling(5).mean()
                val = bool(float(df["close"].iloc[-1]) > float(sma5.iloc[-1]))
        except Exception:
            val = False
        _RSI2_CACHE[market] = (now, val)
        out[market] = val
    return out


def accounts_tick() -> Dict[str, Any]:
    """One management pass over every enabled account (call every 5-15s)."""
    cfg = load_profiles()          # cheap mtime check; reloads engines on change
    out: Dict[str, Any] = {"accounts": {}}
    now = datetime.now(timezone.utc)
    for rt in enabled_runtimes():
        info: Dict[str, Any] = {"account": rt.name, "mode": rt.mode, "actions": []}
        try:
            if rt.mode != "live":
                out["accounts"][rt.name] = info
                continue
            snap = rt.account_snapshot()
            if snap is None:
                info["error"] = "bridge /account unavailable"
                out["accounts"][rt.name] = info
                continue
            balance, equity = snap["balance"], snap["equity"]
            # 1) daily reset / trailing floor update (00:00 UTC Aqua, 17:00 NY BG)
            try:
                crossed = rt.engine.on_tick_or_bar(now, balance, equity)
                if crossed:
                    info["actions"].append("daily_reset")
                    reconcile_strategy_docs()
            except Exception as exc:
                info["error"] = f"on_tick_or_bar: {type(exc).__name__}: {exc}"
            lil_rows, prop_rows = rt.open_order_risk()
            # 2) live floating guard - flatten immediately on EMERGENCY_FLATTEN
            try:
                action, reason, fl = rt.floating_guard(balance, equity, lil_rows, prop_rows)
                info["floating_loss"] = round(fl, 2)
                if action == "EMERGENCY_FLATTEN":
                    info["actions"].append(f"EMERGENCY_FLATTEN:{reason}")
                    info["actions"].extend(rt.flatten_all(reason, now))
                elif action == "BLOCK_NEW":
                    info["actions"].append(f"BLOCK_NEW:{reason}")
            except Exception as exc:
                info["error"] = f"floating_guard: {type(exc).__name__}: {exc}"
            # 3) trade-manager step (limits, partials, BE, time exits)
            quotes: Dict[str, Quote] = {}
            symbols = {t.symbol.upper() for t in rt.tm.trades.values()
                       if t.status in ("PENDING", "OPEN")}
            symbols.update(rt.markets)
            for m in symbols:
                try:
                    q = rt.bget(f"/quote?market={m}", timeout=6) or {}
                    bid, ask = float(q.get("bid") or 0), float(q.get("ask") or 0)
                    if bid > 0 and ask > 0:
                        quotes[m] = Quote(bid=bid, ask=ask)
                        rt._last_quote_ts[m] = time.time()
                except Exception:
                    pass
            try:
                info["actions"].extend(rt.tm.step(now, quotes, _rsi2_exit_symbols()))
            except Exception as exc:
                info["error"] = f"tm.step: {type(exc).__name__}: {exc}"
            # 4) closed trades -> engine (exactly once each)
            try:
                closes = rt.report_closed_trades(now)
                if closes:
                    info["actions"].extend([f"closed:{c}" for c in closes])
                    rt.counters["closes"] += len(closes)
            except Exception as exc:
                info["error"] = f"close_report: {type(exc).__name__}: {exc}"
            info["floor"] = _floor_snapshot(rt)
            # 5) daily summary at the account's own reset boundary
            try:
                _maybe_daily_summary(rt, now)
            except Exception as exc:
                log.warning("[%s] daily summary failed: %s", rt.name, exc)
        except Exception as exc:
            info["error"] = f"{type(exc).__name__}: {exc}"
        out["accounts"][rt.name] = info
    return out


def accounts_monitor_tick() -> Dict[str, Any]:
    """60s heartbeat pass (owner brief): bridge up, terminal connected,
    Algo Trading ON, login guard, feed fresh, self-check ok. Failures alert
    (throttled). One damaged account never blocks the others."""
    out: Dict[str, Any] = {}
    for rt in enabled_runtimes():
        try:
            hb = rt.heartbeat()
            fired = rt.monitor_alerts(hb)
            hb["alerts"] = fired
            out[rt.name] = hb
        except Exception as exc:
            out[rt.name] = {"error": f"{type(exc).__name__}: {exc}"}
    return out


def _maybe_daily_summary(rt: "AccountRuntime", now: datetime) -> None:
    """Send the per-account daily summary at the account's OWN reset boundary
    (00:00 UTC Aqua / 17:00 America/New_York Blue Guardian), then reset the
    counters the next day's summary starts from zero."""
    tz_name = str(rt.acct.get("risk_config", {}).get("daily_reset_tz")
                  or (rt.acct.get("risk_config") or {}).get("daily_reset_tz")
                  or "UTC")
    try:
        from zoneinfo import ZoneInfo
        tz = ZoneInfo(tz_name)
    except Exception:
        tz = timezone.utc
    rc = rt.acct.get("risk_config") or {}
    hour = int(rc.get("daily_reset_hour", 0) or 0)
    minute = int(rc.get("daily_reset_minute", 0) or 0)
    local = now.astimezone(tz)
    boundary = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if local < boundary:
        return
    key = f"{rt.name}:{boundary.isoformat()}"
    if rt._last_summary_key == key:
        return
    rt._last_summary_key = key
    c = rt.counters
    rejects = c["broker_rejects"]
    skips = c["risk_skips"]
    floor = _floor_snapshot(rt)
    try:
        from ..notifications.service import notify
        notify(settings.owner_user_id, "DAILY_SUMMARY",
               f"{rt.name} daily summary ({boundary.strftime('%Y-%m-%d %H:%M')} {tz_name})",
               f"{rt.name} | mode {rt.mode}\n"
               f"Equity: {rt.last_equity or 0:,.2f} | Floor: {floor if floor is not None else 'n/a'}\n"
               f"Signals: {c['signals']} | Trades placed: {c['placed']} | Closes: {c['closes']}\n"
               f"Risk skips: {skips or 'none'}\n"
               f"Broker rejects: {len(rejects)} (target 0)"
               + (f" -> {rejects}" if rejects else ""),
               )
    except Exception:
        pass
    rt.counters = {"signals": 0, "placed": 0, "risk_skips": {},
                   "broker_rejects": [], "login_blocks": 0, "closes": 0}


def _floor_snapshot(rt: AccountRuntime) -> Optional[float]:
    try:
        if rt.kind == "lilfish":
            return round(float(rt.engine.current_floor), 2)
        return round(float(rt.engine.current_floors()[0]), 2)
    except Exception:
        return None


# ---------------------------------------------------------------------------
# boot
# ---------------------------------------------------------------------------
def _mode_overrides_path() -> Optional[str]:
    cfg = load_profiles()
    sd = str((cfg or {}).get("state_dir") or "/var/lib/forexmind/state")
    return os.path.join(sd, "mode_overrides.json")


def apply_mode_overrides() -> Dict[str, str]:
    """Apply persisted mode overrides (state_dir/mode_overrides.json) on top
    of the yaml at boot. Owner-only set_mode writes this file, so an
    emergency flip to record_only SURVIVES container restarts."""
    applied: Dict[str, str] = {}
    path = _mode_overrides_path()
    try:
        with open(path) as fh:
            data = json.load(fh)
    except Exception:
        return applied
    for name, mode in (data or {}).items():
        rt = get_runtimes().get(name)
        if rt is not None and mode in ("live", "record_only"):
            rt.mode = mode
            applied[name] = mode
    return applied


def set_account_mode(name: str, mode: str) -> Dict[str, Any]:
    """Owner-only: flip an account's execution mode NOW + persist it."""
    if mode not in ("live", "record_only"):
        raise ValueError(f"invalid mode {mode!r}")
    rt = get_runtimes().get(name)
    if rt is None:
        raise KeyError(f"unknown account {name}")
    rt.mode = mode
    path = _mode_overrides_path()
    data: Dict[str, str] = {}
    try:
        with open(path) as fh:
            data = json.load(fh)
    except Exception:
        data = {}
    if mode == str((load_profiles().get("accounts", {}).get(name) or {}).get("execution_mode") or "record_only"):
        data.pop(name, None)          # back to the yaml default -> drop override
    else:
        data[name] = mode
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            json.dump(data, fh)
    except Exception:
        pass                          # in-memory flip still took effect
    return {"account": name, "mode": rt.mode, "persisted": bool(data.get(name) == mode)}


def startup() -> Dict[str, Any]:
    """Boot hook: load config, build engines, run the self-check once."""
    cfg = load_profiles(force=True)
    get_runtimes(force_reload=True)
    apply_mode_overrides()
    report = run_self_check(force=True)
    return {"accounts": {n: {"kind": r.kind, "mode": r.mode, "enabled": r.enabled,
                             "strategies": r.active_strategy_ids()}
                         for n, r in get_runtimes().items()},
            "self_check": report}
