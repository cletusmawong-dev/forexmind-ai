"""
Persistent VPS-safe Trade Manager for ForexMind AI (supports LILFISH + PROP_PASS simultaneously).

Handles:
  * Idempotent signal IDs (prevents duplicate orders across retries / restarts)
  * Missed-signal recovery grace window (acts on slightly late bar-closes, rejects stale bars)
  * Pending LIMIT orders: expiry (3h/6h), cancel-if-SL-touched, partial/full fill transitions
  * Open position management:
      - Breakeven / profit-lock moves (+0.75R -> +0.15R for US100 A+ Morning; TP1 -> BE)
      - Partial closes (1/3-1/3-1/3 for R16; 50% at 1R for R3-TSMOM)
      - EOD flat (15:55 America/New_York DST-aware; 16:00 UTC for EURUSD Asian BO; Fri 20:00 UTC)
      - Max-hold time exits (16h DV, 48h R16, 96h R3-TSMOM, 120h S2-B, 10 trading days R3-RSI2)
      - Signal exits (R3-RSI2 D1 close > SMA5)
      - Blue Guardian Funded 2-minute minimum hold guard (on non-emergency exits)
  * Atomic JSON persistence + broker reconciliation on VPS restart
  * Heartbeat timestamp, structured logging, and alert callback hook (e.g. Telegram)
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import os
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Protocol

log = logging.getLogger("forexmind.trade_manager")

GRACE_WINDOW_SEC: Dict[str, int] = {
    "1M": 45,
    "5M": 120,
    "15M": 300,
    "30M": 420,
    "1H": 600,
    "4H": 900,
    "1D": 1800,
}


class BrokerAdapter(Protocol):
    """Minimal broker interface the ForexMind MT5 bridge adapter implements."""

    def modify_sl(self, account_id: str, ticket: str, new_sl: float) -> bool: ...
    def close_position(self, account_id: str, ticket: str, lots: Optional[float] = None, reason: str = "") -> bool: ...
    def cancel_pending(self, account_id: str, ticket: str, reason: str = "") -> bool: ...


@dataclass
class Quote:
    bid: float
    ask: float

    @property
    def mid(self) -> float:
        return 0.5 * (self.bid + self.ask)


@dataclass
class ManagedTrade:
    signal_id: str
    account_id: str
    strategy_id: str
    symbol: str
    direction: str                     # "BUY" | "SELL"
    order_type: str                    # "MARKET" | "LIMIT"
    ticket: str
    status: str                        # "PENDING" | "OPEN" | "CLOSED" | "CANCELLED"
    entry_price: float
    sl: float
    initial_risk_px: float
    lots_initial: float
    lots_remaining: float
    lot_step: float = 0.01
    lot_min: float = 0.01
    created_at_utc: str = ""
    filled_at_utc: Optional[str] = None
    # Limit order management
    limit_expires_utc: Optional[str] = None
    cancel_if_sl_touched: bool = False
    # BE & Partials
    be_trigger_r: Optional[float] = None
    be_lock_r: float = 0.0
    be_moved: bool = False
    partial_tps: List[Dict[str, Any]] = field(default_factory=list)
    # Time / EOD / Friday / Signal exits
    flat_time_utc: Optional[str] = None
    max_hold_hours: Optional[float] = None
    max_hold_trading_days: Optional[int] = None
    friday_flat_utc_hour: Optional[int] = None
    rsi2_signal_exit: bool = False
    min_hold_seconds: int = 0
    # Audit
    closed_reason: Optional[str] = None
    closed_at_utc: Optional[str] = None


def make_signal_id(account_id: str, strategy_id: str, symbol: str, candle_time: str) -> str:
    raw = f"{account_id}|{strategy_id}|{symbol.upper()}|{candle_time}"
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
    return f"SIG-{account_id}-{digest}"


def is_within_grace_window(
    bar_close_utc: datetime, now_utc: datetime, timeframe: str
) -> bool:
    """True if now_utc is after bar_close_utc and within the timeframe's missed-signal grace window."""
    delta = (now_utc - bar_close_utc).total_seconds()
    limit = GRACE_WINDOW_SEC.get(timeframe.upper(), 300)
    return -5.0 <= delta <= float(limit)


def _round_down_step(val: float, step: float) -> float:
    if step <= 0:
        return val
    steps = math.floor((val / step) + 1e-12)
    decimals = max(0, -int(math.floor(math.log10(step)))) if step < 1 else 0
    return round(steps * step, decimals)


def _trading_days_between(start_utc: datetime, end_utc: datetime) -> int:
    if end_utc <= start_utc:
        return 0
    d = start_utc.date()
    end_d = end_utc.date()
    count = 0
    while d < end_d:
        d = d + timedelta(days=1)
        if d.weekday() < 5:
            count += 1
    return count


class TradeManager:
    """Stateful, disk-persisted manager for all pending and open trades across accounts."""

    def __init__(
        self,
        broker: BrokerAdapter,
        state_path: str | Path,
        alert_fn: Optional[Callable[[str, str], None]] = None,
    ) -> None:
        self.broker = broker
        self.state_path = Path(state_path)
        self.alert_fn = alert_fn
        self.trades: Dict[str, ManagedTrade] = {}
        self.seen_signal_ids: Dict[str, str] = {}
        self.last_heartbeat_utc: Optional[str] = None
        self._load()

    def _alert(self, level: str, msg: str) -> None:
        log.info("[%s] %s", level, msg)
        if self.alert_fn is not None:
            try:
                self.alert_fn(level, msg)
            except Exception as exc:
                log.warning("alert_fn failed: %s", exc)

    def _save(self) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "last_heartbeat_utc": self.last_heartbeat_utc,
            "seen_signal_ids": self.seen_signal_ids,
            "trades": {k: asdict(v) for k, v in self.trades.items()},
        }
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=2))
        os.replace(tmp, self.state_path)

    def _load(self) -> None:
        if not self.state_path.exists():
            return
        data = json.loads(self.state_path.read_text())
        self.last_heartbeat_utc = data.get("last_heartbeat_utc")
        self.seen_signal_ids = dict(data.get("seen_signal_ids", {}))
        self.trades = {
            k: ManagedTrade(**v) for k, v in data.get("trades", {}).items()
        }

    # ---------------- IDEMPOTENCY & REGISTRATION ----------------
    def is_duplicate_signal(self, signal_id: str) -> bool:
        return signal_id in self.seen_signal_ids

    def register_trade(self, trade: ManagedTrade) -> bool:
        """Register a newly placed market or limit order. Returns False if duplicate signal_id."""
        if trade.signal_id in self.seen_signal_ids:
            log.info("Duplicate signal ignored: %s", trade.signal_id)
            return False
        self.seen_signal_ids[trade.signal_id] = trade.created_at_utc or datetime.now(timezone.utc).isoformat()
        self.trades[trade.ticket] = trade
        self._save()
        self._alert(
            "INFO",
            f"Registered {trade.order_type} {trade.direction} {trade.symbol} ticket={trade.ticket} "
            f"acct={trade.account_id} lots={trade.lots_remaining}",
        )
        return True

    def on_order_filled(
        self,
        ticket: str,
        fill_price: float,
        filled_lots: float,
        now_utc: datetime,
    ) -> Optional[ManagedTrade]:
        """Transition PENDING limit order to OPEN (supports partial fills)."""
        t = self.trades.get(ticket)
        if t is None:
            return None
        t.status = "OPEN"
        t.entry_price = fill_price
        t.lots_remaining = filled_lots
        if t.filled_at_utc is None:
            t.filled_at_utc = now_utc.isoformat()
        self._save()
        self._alert("INFO", f"Limit filled {t.symbol} ticket={ticket} @ {fill_price} lots={filled_lots}")
        return t

    # ---------------- RESTART RECONCILIATION ----------------
    def reconcile_with_broker(
        self,
        broker_open_tickets: Dict[str, float],
        broker_pending_tickets: Dict[str, float],
        now_utc: datetime,
    ) -> List[str]:
        """Reconcile persisted disk state against live broker tickets after VPS restart."""
        actions: List[str] = []
        for ticket, t in list(self.trades.items()):
            if t.status == "PENDING":
                if ticket in broker_open_tickets:
                    t.status = "OPEN"
                    t.lots_remaining = broker_open_tickets[ticket]
                    t.filled_at_utc = t.filled_at_utc or now_utc.isoformat()
                    actions.append(f"promoted_pending_to_open:{ticket}")
                elif ticket not in broker_pending_tickets:
                    t.status = "CANCELLED"
                    t.closed_reason = "missing_at_broker_on_restart"
                    t.closed_at_utc = now_utc.isoformat()
                    actions.append(f"marked_cancelled:{ticket}")
            elif t.status == "OPEN":
                if ticket in broker_open_tickets:
                    t.lots_remaining = broker_open_tickets[ticket]
                else:
                    t.status = "CLOSED"
                    t.closed_reason = "closed_by_broker_while_offline"
                    t.closed_at_utc = now_utc.isoformat()
                    actions.append(f"marked_closed:{ticket}")
        self.last_heartbeat_utc = now_utc.isoformat()
        self._save()
        return actions

    # ---------------- EMERGENCY FLATTEN ----------------
    def emergency_flatten_account(self, account_id: str, reason: str, now_utc: datetime) -> List[str]:
        """Immediately close ALL open positions and cancel ALL pending orders for an account."""
        closed: List[str] = []
        for ticket, t in list(self.trades.items()):
            if t.account_id != account_id:
                continue
            if t.status == "OPEN":
                if self.broker.close_position(account_id, ticket, lots=None, reason=reason):
                    t.status = "CLOSED"
                    t.lots_remaining = 0.0
                    t.closed_reason = f"EMERGENCY:{reason}"
                    t.closed_at_utc = now_utc.isoformat()
                    closed.append(f"closed:{ticket}")
            elif t.status == "PENDING":
                if self.broker.cancel_pending(account_id, ticket, reason=reason):
                    t.status = "CANCELLED"
                    t.closed_reason = f"EMERGENCY:{reason}"
                    t.closed_at_utc = now_utc.isoformat()
                    closed.append(f"cancelled:{ticket}")
        self._save()
        self._alert("CRITICAL", f"EMERGENCY FLATTEN acct={account_id} reason={reason} actions={closed}")
        return closed

    # ---------------- CONTINUOUS MANAGEMENT LOOP ----------------
    def step(
        self,
        now_utc: datetime,
        quotes: Dict[str, Quote],
        rsi2_exit_symbols: Optional[Dict[str, bool]] = None,
    ) -> List[str]:
        """Run one management tick (call every 5-15s). Returns list of actions executed."""
        actions: List[str] = []
        changed = False
        rsi2_exit_symbols = rsi2_exit_symbols or {}

        for ticket, t in list(self.trades.items()):
            if t.status not in ("PENDING", "OPEN"):
                continue
            q = quotes.get(t.symbol.upper())

            # ---------- PENDING LIMIT MANAGEMENT ----------
            if t.status == "PENDING":
                if t.limit_expires_utc and now_utc >= datetime.fromisoformat(t.limit_expires_utc):
                    if self.broker.cancel_pending(t.account_id, ticket, reason="limit_expired"):
                        t.status = "CANCELLED"
                        t.closed_reason = "limit_expired"
                        t.closed_at_utc = now_utc.isoformat()
                        actions.append(f"cancel_expired:{ticket}")
                        changed = True
                    continue

                if t.cancel_if_sl_touched and q is not None:
                    sl_touched = (t.direction == "BUY" and q.bid <= t.sl) or (
                        t.direction == "SELL" and q.ask >= t.sl
                    )
                    if sl_touched:
                        if self.broker.cancel_pending(t.account_id, ticket, reason="sl_touched_before_fill"):
                            t.status = "CANCELLED"
                            t.closed_reason = "sl_touched_before_fill"
                            t.closed_at_utc = now_utc.isoformat()
                            actions.append(f"cancel_sl_touched:{ticket}")
                            changed = True
                continue

            # ---------- OPEN POSITION MANAGEMENT ----------
            filled_dt = datetime.fromisoformat(t.filled_at_utc) if t.filled_at_utc else now_utc
            held_sec = (now_utc - filled_dt).total_seconds()
            can_voluntary_close = held_sec >= t.min_hold_seconds

            # 1. EOD flat (e.g. 15:55 America/New_York or 16:00 UTC)
            if t.flat_time_utc and now_utc >= datetime.fromisoformat(t.flat_time_utc):
                if can_voluntary_close and self.broker.close_position(t.account_id, ticket, None, "eod_flat"):
                    t.status = "CLOSED"
                    t.lots_remaining = 0.0
                    t.closed_reason = "eod_flat"
                    t.closed_at_utc = now_utc.isoformat()
                    actions.append(f"eod_flat:{ticket}")
                    changed = True
                continue

            # 2. Friday flat (e.g. Fri 20:00 UTC)
            if t.friday_flat_utc_hour is not None and now_utc.weekday() == 4 and now_utc.hour >= t.friday_flat_utc_hour:
                if can_voluntary_close and self.broker.close_position(t.account_id, ticket, None, "friday_flat"):
                    t.status = "CLOSED"
                    t.lots_remaining = 0.0
                    t.closed_reason = "friday_flat"
                    t.closed_at_utc = now_utc.isoformat()
                    actions.append(f"friday_flat:{ticket}")
                    changed = True
                continue

            # 3. Max-hold hours (16h / 48h / 96h / 120h)
            if t.max_hold_hours is not None and held_sec >= t.max_hold_hours * 3600.0:
                if can_voluntary_close and self.broker.close_position(t.account_id, ticket, None, "max_hold_hours"):
                    t.status = "CLOSED"
                    t.lots_remaining = 0.0
                    t.closed_reason = "max_hold_hours"
                    t.closed_at_utc = now_utc.isoformat()
                    actions.append(f"max_hold_hours:{ticket}")
                    changed = True
                continue

            # 4. Max-hold trading days (R3-RSI2 = 10 trading days)
            if t.max_hold_trading_days is not None and _trading_days_between(filled_dt, now_utc) >= t.max_hold_trading_days:
                if can_voluntary_close and self.broker.close_position(t.account_id, ticket, None, "max_hold_days"):
                    t.status = "CLOSED"
                    t.lots_remaining = 0.0
                    t.closed_reason = "max_hold_days"
                    t.closed_at_utc = now_utc.isoformat()
                    actions.append(f"max_hold_days:{ticket}")
                    changed = True
                continue

            # 5. RSI2 signal exit (D1 close > SMA5)
            if t.rsi2_signal_exit and rsi2_exit_symbols.get(t.symbol.upper(), False):
                if can_voluntary_close and self.broker.close_position(t.account_id, ticket, None, "rsi2_d1_sma5_exit"):
                    t.status = "CLOSED"
                    t.lots_remaining = 0.0
                    t.closed_reason = "rsi2_d1_sma5_exit"
                    t.closed_at_utc = now_utc.isoformat()
                    actions.append(f"rsi2_signal_exit:{ticket}")
                    changed = True
                continue

            if q is None or t.initial_risk_px <= 0:
                continue

            # Mark-to-market exit price for R calculation
            exit_px = q.bid if t.direction == "BUY" else q.ask
            sign = 1.0 if t.direction == "BUY" else -1.0
            cur_r = sign * (exit_px - t.entry_price) / t.initial_risk_px

            # 6. Partial TPs (e.g. R16 1/3-1/3-1/3 or R3-TSMOM 50% at 1R + BE)
            for leg in t.partial_tps:
                if leg.get("done"):
                    continue
                target_px = float(leg["price"])
                hit = (t.direction == "BUY" and exit_px >= target_px) or (
                    t.direction == "SELL" and exit_px <= target_px
                )
                if hit and can_voluntary_close:
                    frac = float(leg["fraction"])
                    close_lots = _round_down_step(t.lots_initial * frac, t.lot_step)
                    close_lots = min(close_lots, t.lots_remaining)
                    if close_lots >= t.lot_min:
                        if self.broker.close_position(t.account_id, ticket, close_lots, f"partial_{leg.get('name', 'tp')}"):
                            t.lots_remaining = round(t.lots_remaining - close_lots, 6)
                            leg["done"] = True
                            actions.append(f"partial:{ticket}:{leg.get('name', 'tp')}:{close_lots}")
                            changed = True
                            if leg.get("move_be") and not t.be_moved:
                                new_sl = t.entry_price + sign * float(leg.get("be_lock_r", 0.0)) * t.initial_risk_px
                                if self.broker.modify_sl(t.account_id, ticket, new_sl):
                                    t.sl = new_sl
                                    t.be_moved = True
                                    actions.append(f"be_after_partial:{ticket}:{new_sl:.5f}")
                            if t.lots_remaining < t.lot_min:
                                t.status = "CLOSED"
                                t.closed_reason = "all_partials_filled"
                                t.closed_at_utc = now_utc.isoformat()

            # 7. Breakeven / Profit-lock move (e.g. US100 A+ Morning: +0.75R -> +0.15R)
            if t.status == "OPEN" and t.be_trigger_r is not None and not t.be_moved and cur_r >= t.be_trigger_r:
                new_sl = t.entry_price + sign * t.be_lock_r * t.initial_risk_px
                better = (t.direction == "BUY" and new_sl > t.sl) or (t.direction == "SELL" and new_sl < t.sl)
                if better and self.broker.modify_sl(t.account_id, ticket, new_sl):
                    t.sl = new_sl
                    t.be_moved = True
                    actions.append(f"be_move:{ticket}:{new_sl:.5f}")
                    changed = True

        self.last_heartbeat_utc = now_utc.isoformat()
        if changed or not self.state_path.exists():
            self._save()
        return actions
