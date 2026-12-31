"""
Risk Engine for Account Profile "LILFISH" (Aqua 2 Step Pro $5K Live & Post-Pass Funded Accounts).

Rules enforced:
  * Trailing floor: at each 00:00 UTC reset,
        floor = max(previous floor, max(balance, equity) - $500).
    Initial floor = current_floor_usd (from the Aqua dashboard), or
    max(static_floor_usd, max(balance, equity) - $500) if no dashboard value is given.
    The floor is persisted and never moves down.
  * Sizing by cushion = equity - current floor:
      - cushion < $300                 -> $15 / trade, max 3 open
      - $300 <= cushion < $500         -> $30 / trade, max 3 open
      - cushion >= $500                -> $40 / trade, max 2 open
  * Floor guard: block new trades if open + pending + new risk and today's realized loss
    could bring the account within $10 of the floor. Flatten if equity <= floor + $10.
  * Blue Guardian funded accounts use drawdown_type="static": their static floor and
    absolute-equity ladder are retained unchanged.
  * Open-risk cap: sum of initial risk-to-stop across all open + pending orders + new trade <= $90.
  * Max 1 open position/pending order per symbol across all strategies.
  * Daily stop: no new trades once day's realized + floating P/L <= -$150; reset 00:00 UTC.
  * Live floating-loss monitor (call every 5-15s):
      - floating_loss >= $90 -> BLOCK_NEW
      - floating_loss >= $95 -> EMERGENCY_FLATTEN
  * Broker lot calculation with stop-level recomputation, round-down to lot_step, and >20% min-lot skip.
"""
from __future__ import annotations

import json
import math
import os
from dataclasses import asdict, dataclass, field
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Optional, Tuple
from zoneinfo import ZoneInfo

from .lot_sizing import LotResult, SymbolSpec, calculate_lots


def _finite(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def next_trailing_floor(previous_floor: float, balance: float, equity: float, max_loss_usd: float) -> float:
    """Shared Aqua 2 Step Pro trailing calculation, used only at a daily reset."""
    return max(float(previous_floor), max(float(balance), float(equity)) - float(max_loss_usd))


@dataclass(frozen=True)
class OpenOrderRisk:
    symbol: str
    strategy_id: str
    risk_usd: float
    floating_pnl_usd: float = 0.0
    is_pending: bool = False


@dataclass(frozen=True)
class LilfishRiskConfig:
    account_name: str = "LILFISH"
    starting_balance: float = 5000.0
    static_floor_usd: float = 4500.0
    broker_daily_loss_usd: float = 250.0
    daily_stop_usd: float = -150.0
    floating_cap_usd: float = 100.0
    open_risk_cap_usd: float = 90.0
    floating_block_usd: float = 90.0
    floating_flatten_usd: float = 95.0
    max_per_symbol: int = 1
    max_trades_per_symbol_per_day: int = 1
    tier_low_risk_usd: float = 15.0
    tier_low_max_open: int = 3
    tier_mid_risk_usd: float = 30.0
    tier_mid_max_open: int = 3
    tier_high_threshold_usd: float = 5250.0
    tier_high_risk_usd: float = 40.0
    tier_high_max_open: int = 2
    daily_reset_tz: str = "UTC"
    daily_reset_hour: int = 0
    daily_reset_minute: int = 0
    min_hold_seconds: int = 0
    max_min_lot_overshoot_pct: float = 0.20
    # LILFISH live and funded Aqua 2 Step Pro use a trailing floor.
    # Blue Guardian funded explicitly uses "static" and keeps its previous ladder.
    drawdown_type: str = "trailing_eod"
    trailing_max_loss_usd: float = 500.0
    current_floor_usd: Optional[float] = None   # optional dashboard seed, applied once
    cushion_mid_usd: float = 300.0              # cushion >= 300 -> tier_mid_risk_usd
    cushion_high_usd: float = 500.0             # cushion >= 500 -> tier_high_risk_usd
    floor_flatten_buffer_usd: float = 10.0

    def __post_init__(self) -> None:
        if self.drawdown_type not in ("trailing_eod", "static"):
            raise ValueError(f"unknown drawdown_type {self.drawdown_type!r}")
        if self.drawdown_type == "trailing_eod":
            for name in ("starting_balance", "static_floor_usd", "trailing_max_loss_usd",
                         "cushion_mid_usd", "cushion_high_usd", "floor_flatten_buffer_usd"):
                if not _finite(getattr(self, name)):
                    raise ValueError(f"{name} must be a finite number")
            if self.trailing_max_loss_usd <= 0:
                raise ValueError("trailing_max_loss_usd must be positive")
            if not 0 < self.cushion_mid_usd < self.cushion_high_usd:
                raise ValueError("cushion thresholds must satisfy 0 < cushion_mid_usd < cushion_high_usd")
            if self.floor_flatten_buffer_usd < 0:
                raise ValueError("floor_flatten_buffer_usd cannot be negative")
            seed = self.current_floor_usd
            if seed is not None and (not _finite(seed) or seed < self.static_floor_usd):
                raise ValueError(
                    f"current_floor_usd must be null or a number >= {self.static_floor_usd:g}; got {seed!r}"
                )


@dataclass(frozen=True)
class LilfishAccountState:
    balance: float
    equity: float
    daily_ref_equity: float
    day_realized_pnl_usd: float = 0.0
    open_orders: Tuple[OpenOrderRisk, ...] = ()
    trades_today_by_symbol: Dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class RiskDecision:
    allow: bool
    risk_usd: float
    lots: float
    adjusted_sl: float
    effective_risk_usd: float
    reason: str
    sl_was_adjusted: bool = False


@dataclass(frozen=True)
class FloatingGuardAction:
    action: str          # "OK" | "BLOCK_NEW" | "EMERGENCY_FLATTEN"
    floating_loss_usd: float
    reason: str


def has_crossed_daily_reset(
    last_reset_utc: Optional[datetime],
    now_utc: datetime,
    tz_name: str,
    reset_hour: int,
    reset_minute: int = 0,
) -> Tuple[bool, datetime]:
    """Return (crossed, current_period_reset_utc) for a DST-aware daily reset boundary."""
    tz = ZoneInfo(tz_name)
    now_local = now_utc.astimezone(tz)
    today_boundary_local = datetime.combine(
        now_local.date(), time(reset_hour, reset_minute), tzinfo=tz
    )
    if now_local < today_boundary_local:
        prev_date = now_local.date() - timedelta(days=1)
        boundary_local = datetime.combine(prev_date, time(reset_hour, reset_minute), tzinfo=tz)
    else:
        boundary_local = today_boundary_local
    boundary_utc = boundary_local.astimezone(timezone.utc)
    if last_reset_utc is None or last_reset_utc.astimezone(timezone.utc) < boundary_utc:
        return True, boundary_utc
    return False, boundary_utc


@dataclass
class LilfishPersistedState:
    account_name: str = "LILFISH"
    trailing_floor_usd: Optional[float] = None
    daily_ref: Optional[float] = None
    last_reset_utc: Optional[str] = None
    day_realized_pnl_usd: float = 0.0
    applied_seed_usd: Optional[float] = None

    def save(self, path: str | Path) -> None:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(p.suffix + ".tmp")
        tmp.write_text(json.dumps(asdict(self), indent=2))
        os.replace(tmp, p)

    @classmethod
    def load(cls, path: str | Path) -> "LilfishPersistedState":
        try:
            data = json.loads(Path(path).read_text())
            st = cls(**data)
            if not _finite(st.trailing_floor_usd) or not _finite(st.daily_ref):
                raise ValueError("missing or invalid floor/daily reference")
            if not _finite(st.day_realized_pnl_usd):
                raise ValueError("invalid daily realized P/L")
            if not st.last_reset_utc or datetime.fromisoformat(st.last_reset_utc).tzinfo is None:
                raise ValueError("missing or invalid reset time")
            return st
        except Exception as exc:
            raise ValueError(
                f"cannot read Lilfish risk state {path}: {exc}; refusing to reset the trailing floor"
            ) from exc


class LilfishRiskEngine:
    def __init__(self, config: Optional[LilfishRiskConfig] = None, state_path: Optional[str | Path] = None) -> None:
        self.cfg = config or LilfishRiskConfig()
        self.state_path = Path(state_path) if state_path else None
        self.saved = LilfishPersistedState(account_name=self.cfg.account_name)
        self._managed_by_prop = False
        if self.state_path and self.state_path.exists():
            self.saved = LilfishPersistedState.load(self.state_path)
            if self.saved.account_name != self.cfg.account_name:
                raise ValueError(
                    f"saved risk state {self.state_path} belongs to '{self.saved.account_name}', "
                    f"not '{self.cfg.account_name}'"
                )
            if self.trailing:
                if float(self.saved.trailing_floor_usd) < self.cfg.static_floor_usd:
                    raise ValueError("saved Lilfish trailing floor is below the initial minimum floor")
                seed = self.cfg.current_floor_usd
                if seed is not None:
                    old = LilfishPersistedState(**asdict(self.saved))
                    self.saved.trailing_floor_usd = max(float(self.saved.trailing_floor_usd), float(seed))
                    self.saved.applied_seed_usd = float(seed)
                    if self.saved != old:
                        self._save_or_restore(old)

    @classmethod
    def from_account_profile(cls, name: str, acct: Dict[str, Any]) -> "LilfishRiskEngine":
        """Build the standalone LILFISH engine from its account_profiles.yaml entry."""
        cfg = lilfish_config_from_account_profile(name, acct)
        path = acct.get("risk_state_file")
        if not path:
            raise ValueError(f"{name} requires risk_state_file to persist its trailing floor")
        return cls(cfg, state_path=path)

    @property
    def trailing(self) -> bool:
        return self.cfg.drawdown_type == "trailing_eod"

    @property
    def current_floor(self) -> float:
        if not self.trailing:
            return self.cfg.static_floor_usd
        if self.saved.trailing_floor_usd is not None:
            if self._managed_by_prop:
                return self.saved.trailing_floor_usd
            return max(self.cfg.static_floor_usd, self.saved.trailing_floor_usd)
        if self.cfg.current_floor_usd is not None:
            return float(self.cfg.current_floor_usd)
        return self.cfg.static_floor_usd

    def current_floors(self) -> Tuple[float, float]:
        """Return (maximum-loss floor, broker daily-loss floor)."""
        ref = self.saved.daily_ref if self.saved.daily_ref is not None else self.cfg.starting_balance
        # Aqua daily loss is 5% of the daily reference, as for the prop engine.
        daily_limit = self.cfg.broker_daily_loss_usd
        if self.trailing:
            daily_limit = ref * (self.cfg.broker_daily_loss_usd / self.cfg.starting_balance)
        return self.current_floor, ref - daily_limit

    def _save_or_restore(self, old: LilfishPersistedState) -> None:
        if self.state_path:
            try:
                self.saved.save(self.state_path)
            except Exception:
                self.saved = old
                raise

    def sync_managed_floor(self, floor: float) -> None:
        """Used by PropPassRiskEngine, which persists the authoritative floor for its account."""
        self._managed_by_prop = True
        self.saved.trailing_floor_usd = float(floor)

    def on_tick_or_bar(
        self,
        now_utc: datetime,
        balance: float,
        equity: float,
        start_of_day_reference: Optional[float] = None,
    ) -> bool:
        """Update and save the daily reference and trailing floor. Call every 5-15 seconds.

        start_of_day_reference is optional and used only on the very first initialization:
        max(balance, equity) at that day's 00:00 UTC reset. Otherwise the first observed
        max(balance, equity) is used.
        """
        if self._managed_by_prop:
            raise RuntimeError("prop-funded Lilfish is updated through PropPassRiskEngine.on_tick_or_bar()")
        if now_utc.tzinfo is None:
            raise ValueError("now_utc must be timezone-aware")
        if not _finite(balance) or not _finite(equity):
            raise ValueError("balance and equity must be finite numbers")
        last = datetime.fromisoformat(self.saved.last_reset_utc) if self.saved.last_reset_utc else None
        crossed, boundary = has_crossed_daily_reset(
            last, now_utc, self.cfg.daily_reset_tz, self.cfg.daily_reset_hour, self.cfg.daily_reset_minute
        )
        if not crossed:
            return False
        ref = max(float(balance), float(equity))
        first = self.saved.last_reset_utc is None
        if first and start_of_day_reference is not None:
            if not _finite(start_of_day_reference):
                raise ValueError("start_of_day_reference must be a finite number")
            ref = float(start_of_day_reference)
        old = LilfishPersistedState(**asdict(self.saved))
        if self.trailing:
            if first:
                if self.cfg.current_floor_usd is not None:
                    floor = float(self.cfg.current_floor_usd)
                else:
                    floor = next_trailing_floor(self.cfg.static_floor_usd, ref, ref, self.cfg.trailing_max_loss_usd)
                self.saved.applied_seed_usd = (
                    float(self.cfg.current_floor_usd) if self.cfg.current_floor_usd is not None else None
                )
            else:
                floor = next_trailing_floor(self.current_floor, balance, equity, self.cfg.trailing_max_loss_usd)
            self.saved.trailing_floor_usd = floor
        else:
            self.saved.trailing_floor_usd = self.cfg.static_floor_usd
        self.saved.daily_ref = ref
        self.saved.last_reset_utc = boundary.isoformat()
        self.saved.day_realized_pnl_usd = 0.0
        self._save_or_restore(old)
        return True

    def record_closed_trade(self, net_pnl_usd: float) -> None:
        """Call once whenever a LILFISH trade closes, after on_tick_or_bar() for the current time."""
        if self.saved.last_reset_utc is None:
            raise RuntimeError("call on_tick_or_bar() before recording closed trades")
        if not _finite(net_pnl_usd):
            raise ValueError("net_pnl_usd must be a finite number")
        old = LilfishPersistedState(**asdict(self.saved))
        self.saved.day_realized_pnl_usd += float(net_pnl_usd)
        self._save_or_restore(old)

    def build_account_state(
        self,
        balance: float,
        equity: float,
        open_orders: Tuple[OpenOrderRisk, ...] = (),
        trades_today_by_symbol: Optional[Dict[str, int]] = None,
    ) -> LilfishAccountState:
        """Create the state passed to evaluate_entry() and check_floating_guard()."""
        if self.saved.daily_ref is None:
            raise RuntimeError("call on_tick_or_bar(now_utc, balance, equity) first")
        return LilfishAccountState(
            balance=balance,
            equity=equity,
            daily_ref_equity=self.saved.daily_ref,
            day_realized_pnl_usd=self.saved.day_realized_pnl_usd,
            open_orders=tuple(open_orders),
            trades_today_by_symbol=dict(trades_today_by_symbol or {}),
        )

    def current_tier(self, equity: float) -> Tuple[float, int]:
        """Return (risk_usd, max_open_trades) for current equity."""
        if self.trailing:
            cushion = equity - self.current_floor
            if cushion < self.cfg.cushion_mid_usd:
                return self.cfg.tier_low_risk_usd, self.cfg.tier_low_max_open
            if cushion >= self.cfg.cushion_high_usd:
                return self.cfg.tier_high_risk_usd, self.cfg.tier_high_max_open
            return self.cfg.tier_mid_risk_usd, self.cfg.tier_mid_max_open
        if equity < self.cfg.starting_balance:
            return self.cfg.tier_low_risk_usd, self.cfg.tier_low_max_open
        if equity > self.cfg.tier_high_threshold_usd:
            return self.cfg.tier_high_risk_usd, self.cfg.tier_high_max_open
        return self.cfg.tier_mid_risk_usd, self.cfg.tier_mid_max_open

    def live_floating_loss_usd(self, state: LilfishAccountState) -> float:
        """Positive number representing current unrealized loss across open positions."""
        open_pnl = sum(o.floating_pnl_usd for o in state.open_orders if not o.is_pending)
        eq_float = state.equity - state.balance
        worst_pnl = min(open_pnl, eq_float)
        return max(0.0, -worst_pnl)

    def check_floating_guard(self, state: LilfishAccountState) -> FloatingGuardAction:
        """Live floating-loss monitor — run every 5-15s on open positions."""
        fl = self.live_floating_loss_usd(state)
        if self.trailing:
            floor = self.current_floor
            if state.equity <= floor + self.cfg.floor_flatten_buffer_usd:
                return FloatingGuardAction(
                    "EMERGENCY_FLATTEN",
                    round(fl, 2),
                    f"equity_USD_{state.equity:.2f}_near_trailing_floor_USD_{floor:.2f}",
                )
        if fl >= self.cfg.floating_flatten_usd:
            return FloatingGuardAction(
                "EMERGENCY_FLATTEN",
                round(fl, 2),
                f"floating_loss_USD_{fl:.2f}_gte_flatten_limit_USD_{self.cfg.floating_flatten_usd:.2f}",
            )
        if fl >= self.cfg.floating_block_usd:
            return FloatingGuardAction(
                "BLOCK_NEW",
                round(fl, 2),
                f"floating_loss_USD_{fl:.2f}_gte_block_limit_USD_{self.cfg.floating_block_usd:.2f}",
            )
        if not self.trailing and state.equity <= self.cfg.static_floor_usd + 20.0:
            return FloatingGuardAction(
                "EMERGENCY_FLATTEN",
                round(fl, 2),
                f"equity_USD_{state.equity:.2f}_near_static_floor_USD_{self.cfg.static_floor_usd:.2f}",
            )
        return FloatingGuardAction("OK", round(fl, 2), "ok")

    def _day_realized(self, state: LilfishAccountState) -> float:
        """Today's realized P/L; use the persisted standalone value if it is worse."""
        if self.trailing and not self._managed_by_prop and self.saved.last_reset_utc is not None:
            return min(state.day_realized_pnl_usd, self.saved.day_realized_pnl_usd)
        return state.day_realized_pnl_usd

    def _trailing_floor_at_risk(self, state: LilfishAccountState, committed_risk: float) -> bool:
        """True if all committed stops being hit could put equity within $10 of the floor."""
        realized = self._day_realized(state)
        # Current balance already reflects today's closed trades, so reconstruct the
        # balance at the start of the day and deduct today's net realized loss once.
        caller_base = state.balance - state.day_realized_pnl_usd
        base = min(state.balance, caller_base - max(0.0, -realized))
        projected = base - committed_risk

        # Gaps can make an open loss larger than the recorded stop risk.
        used = sum(max(0.0, o.risk_usd) for o in state.open_orders)
        excess_float = max(0.0, self.live_floating_loss_usd(state) - used)
        projected -= excess_float
        return projected <= self.current_floor + self.cfg.floor_flatten_buffer_usd

    def evaluate_entry(
        self,
        state: LilfishAccountState,
        symbol: str,
        strategy_id: str,
        entry_price: float,
        stop_price: float,
        direction: str,
        spec: SymbolSpec,
    ) -> RiskDecision:
        sym = symbol.upper()

        if self.trailing:
            if self.saved.trailing_floor_usd is None:
                return RiskDecision(False, 0.0, 0.0, stop_price, 0.0, "trailing_floor_not_initialized")
        elif state.equity <= self.cfg.static_floor_usd + 50.0:
            return RiskDecision(False, 0.0, 0.0, stop_price, 0.0, "near_static_floor")

        guard = self.check_floating_guard(state)
        if guard.action != "OK":
            return RiskDecision(False, 0.0, 0.0, stop_price, 0.0, guard.reason)

        open_float_pnl = sum(o.floating_pnl_usd for o in state.open_orders if not o.is_pending)
        day_total_pnl = state.day_realized_pnl_usd + open_float_pnl
        eq_from_ref = state.equity - state.daily_ref_equity
        day_values = [day_total_pnl, eq_from_ref]
        if self.trailing and not self._managed_by_prop:
            day_values.append(self.saved.day_realized_pnl_usd + open_float_pnl)
            if self.saved.daily_ref is not None:
                day_values.append(state.equity - self.saved.daily_ref)
        if min(day_values) <= self.cfg.daily_stop_usd:
            return RiskDecision(False, 0.0, 0.0, stop_price, 0.0, "daily_stop_reached")

        if sum(1 for o in state.open_orders if o.symbol.upper() == sym) >= self.cfg.max_per_symbol:
            return RiskDecision(False, 0.0, 0.0, stop_price, 0.0, "max_per_symbol_reached")
        if state.trades_today_by_symbol.get(sym, 0) >= self.cfg.max_trades_per_symbol_per_day:
            return RiskDecision(False, 0.0, 0.0, stop_price, 0.0, "max_trades_per_symbol_today")

        target_risk, max_open = self.current_tier(state.equity)
        if len(state.open_orders) >= max_open:
            return RiskDecision(False, 0.0, 0.0, stop_price, 0.0, "max_open_trades_reached")

        used_open_risk = sum(max(0.0, o.risk_usd) for o in state.open_orders)
        if used_open_risk + target_risk > self.cfg.open_risk_cap_usd + 1e-9:
            return RiskDecision(False, 0.0, 0.0, stop_price, 0.0, "open_risk_cap_exceeded")

        if self.trailing and self._trailing_floor_at_risk(state, used_open_risk + target_risk):
            return RiskDecision(False, 0.0, 0.0, stop_price, 0.0, "trailing_floor_risk")

        lr: LotResult = calculate_lots(
            risk_usd=target_risk,
            entry_price=entry_price,
            stop_price=stop_price,
            direction=direction,
            spec=spec,
            max_min_lot_overshoot_pct=self.cfg.max_min_lot_overshoot_pct,
        )
        if not lr.allow:
            return RiskDecision(False, 0.0, 0.0, lr.adjusted_sl, lr.effective_risk_usd, lr.reason, lr.sl_was_adjusted)

        if used_open_risk + lr.effective_risk_usd > self.cfg.open_risk_cap_usd + 1e-9:
            return RiskDecision(
                False, 0.0, 0.0, lr.adjusted_sl, lr.effective_risk_usd,
                "open_risk_cap_exceeded_after_lot_rounding", lr.sl_was_adjusted
            )

        if self.trailing and self._trailing_floor_at_risk(state, used_open_risk + lr.effective_risk_usd):
            return RiskDecision(
                False, 0.0, 0.0, lr.adjusted_sl, lr.effective_risk_usd,
                "trailing_floor_risk_after_lot_rounding", lr.sl_was_adjusted
            )

        return RiskDecision(
            True, target_risk, lr.lots, lr.adjusted_sl, lr.effective_risk_usd, "ok", lr.sl_was_adjusted
        )


def lilfish_config_from_account_profile(name: str, acct: Dict[str, Any]) -> LilfishRiskConfig:
    """Validate and convert the live LILFISH profile."""
    if acct.get("risk_engine") != "LilfishRiskEngine":
        raise ValueError(f"{name} must use risk_engine: LilfishRiskEngine")
    if name == "LILFISH":
        firm = acct.get("firm")
        if firm != "aqua_2step_pro":
            raise ValueError("LILFISH is the live Aqua Funded 2 Step Pro account; set firm: aqua_2step_pro")
        broker = str(acct.get("broker", "")).lower().replace(" ", "").replace("_", "")
        if broker != "aquafunded":
            raise ValueError("LILFISH broker must be AquaFunded")
    raw = dict(acct.get("risk_config") or {})
    if name == "LILFISH":
        if raw.get("drawdown_type") != "trailing_eod":
            raise ValueError("LILFISH risk_config.drawdown_type must be trailing_eod")
        if (raw.get("daily_reset_tz", "UTC"), raw.get("daily_reset_hour", 0),
                raw.get("daily_reset_minute", 0)) != ("UTC", 0, 0):
            raise ValueError("LILFISH daily reset must be 00:00 UTC")
        base = float(raw.get("starting_balance", acct.get("starting_balance_usd", 5000.0)))
        if raw.get("trailing_max_loss_usd", 500.0) != 500.0 or raw.get("static_floor_usd", 4500.0) != 4500.0:
            raise ValueError("LILFISH Aqua 2 Step Pro requires $500 trailing loss and a $4,500 initial floor")
        if base != 5000.0 or float(acct.get("starting_balance_usd", base)) != base:
            raise ValueError("LILFISH starting balance must be 5000")
    raw.setdefault("account_name", name)
    try:
        cfg = LilfishRiskConfig(**raw)
    except TypeError as exc:
        raise ValueError(f"invalid {name} risk_config: {exc}") from exc
    ZoneInfo(cfg.daily_reset_tz)
    return cfg
