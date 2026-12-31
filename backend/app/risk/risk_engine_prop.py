"""
Firm-agnostic risk engine & phase state machine for two-step prop challenge accounts.

Select the firm with PropRiskConfig(firm="blue_guardian" | "aqua_2step_pro").
All firm-specific rules live in firm_rules.FIRM_RULES. Default remains Blue Guardian.

Phases: phase1 -> phase2 -> funded. On funded, the account switches to Lilfish rules
using the selected firm's funded limits. State is persisted to JSON for VPS restarts.
"""
from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Literal, Optional, Tuple

from .firm_rules import BG_LEVERAGE, FIRM_RULES, R21_SIZING, FirmRules, get_firm_rules
from .lot_sizing import LotResult, SymbolSpec, calculate_lots
from .risk_engine_lilfish import (
    FloatingGuardAction,
    LilfishAccountState,
    LilfishRiskConfig,
    LilfishRiskEngine,
    OpenOrderRisk,
    RiskDecision,
    has_crossed_daily_reset,
    next_trailing_floor,
)

Stage = Literal["phase1", "phase2", "funded"]
Mode = Literal["winner", "balanced", "safe"]

# Backward-compatible Blue Guardian constants. The engine itself uses the selected firm table.
BASE_RISK_USD = R21_SIZING
TARGETS_USD: Dict[str, Optional[float]] = {
    "phase1": FIRM_RULES["blue_guardian"].phase1_target_usd,
    "phase2": FIRM_RULES["blue_guardian"].phase2_target_usd,
    "funded": None,
}

_UNSET: Any = object()


def _firm_field():
    return field(default=_UNSET)


_FROM_TABLE = {
    "static_max_loss_usd": "static_max_loss_usd",
    "broker_daily_loss_usd": "broker_daily_loss_usd",
    "daily_risk_cap_usd": "daily_risk_cap_usd",
    "max_open": "max_open",
    "max_per_symbol": "max_per_symbol",
    "target_cap_mult": "target_cap_mult",
    "min_day_risk_usd": "min_day_risk_usd",
    "min_trade_risk_usd": "min_trade_risk_usd",
    "min_profitable_days": "min_profitable_days",
    "min_profitable_day_usd": "min_profitable_day_usd",
    "margin_cap_pct": "margin_cap_pct",
    "daily_reset_tz": "daily_reset_tz",
    "daily_reset_hour": "daily_reset_hour",
    "daily_reset_minute": "daily_reset_minute",
    "max_min_lot_overshoot_pct": "max_min_lot_overshoot_pct",
    "phase1_target_usd": "phase1_target_usd",
    "phase2_target_usd": "phase2_target_usd",
    "challenge_floating_cap_usd": "challenge_floating_cap_usd",
    "challenge_open_risk_cap_usd": "challenge_open_risk_cap_usd",
}


@dataclass(frozen=True)
class PropOpenPosition:
    symbol: str
    strategy_id: str
    risk_usd: float
    used_margin_usd: float
    floating_pnl_usd: float = 0.0
    is_pending: bool = False


@dataclass(frozen=True)
class PropRiskConfig:
    """Unspecified fields are filled from FIRM_RULES[firm]."""
    account_name: str = "PROP_PASS"
    mode: Mode = "winner"
    starting_balance: float = 5000.0
    static_max_loss_usd: float = _firm_field()
    broker_daily_loss_usd: float = _firm_field()
    daily_risk_cap_usd: float = _firm_field()
    max_open: int = _firm_field()
    max_per_symbol: int = _firm_field()
    target_cap_mult: float = _firm_field()
    min_day_risk_usd: float = _firm_field()
    min_trade_risk_usd: float = _firm_field()
    min_profitable_days: int = _firm_field()
    min_profitable_day_usd: float = _firm_field()
    margin_cap_pct: float = _firm_field()
    daily_reset_tz: str = _firm_field()
    daily_reset_hour: int = _firm_field()
    daily_reset_minute: int = _firm_field()
    max_min_lot_overshoot_pct: float = _firm_field()
    firm: str = "blue_guardian"
    phase1_target_usd: float = _firm_field()
    phase2_target_usd: float = _firm_field()
    challenge_floating_cap_usd: Optional[float] = _firm_field()
    challenge_open_risk_cap_usd: Optional[float] = _firm_field()

    def __post_init__(self) -> None:
        rules = get_firm_rules(self.firm)
        for name, src in _FROM_TABLE.items():
            if getattr(self, name) is _UNSET:
                object.__setattr__(self, name, getattr(rules, src))
        if self.mode not in R21_SIZING:
            raise ValueError(f"unknown sizing mode {self.mode!r}")

    @classmethod
    def for_firm(cls, firm: str, **kwargs: Any) -> "PropRiskConfig":
        return cls(firm=firm, **kwargs)


@dataclass
class PropPhaseState:
    stage: Stage = "phase1"
    starting_balance: float = 5000.0
    # Daily reference = max(balance, equity) at the firm's reset.
    # Field name kept for compatibility with existing state files.
    daily_ref_5pm_ny: float = 5000.0
    last_reset_utc: Optional[str] = None
    profitable_days_ge_25: int = 0
    today_closed_pnl_usd: float = 0.0
    today_counted_profitable: bool = False
    phase_complete: bool = False
    funded_activated_utc: Optional[str] = None
    firm: Optional[str] = None
    trailing_floor_usd: Optional[float] = None
    # Funded reward-cycle tracking (only used when the firm has a funded consistency rule)
    reward_daily_pnl: Dict[str, float] = field(default_factory=dict)

    @property
    def daily_ref(self) -> float:
        return self.daily_ref_5pm_ny

    def save(self, path: str | Path) -> None:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        data = asdict(self)
        if data.get("firm") is None:
            data.pop("firm", None)
        if data.get("trailing_floor_usd") is None:
            data.pop("trailing_floor_usd", None)
        if not data.get("reward_daily_pnl"):
            data.pop("reward_daily_pnl", None)
        tmp.write_text(json.dumps(data, indent=2))
        os.replace(tmp, p)

    @classmethod
    def load(cls, path: str | Path) -> "PropPhaseState":
        p = Path(path)
        if not p.exists():
            return cls()
        data = json.loads(p.read_text())
        return cls(**data)


class PropPassRiskEngine:
    """Two-step challenge risk engine driven by a firm rules table, with Lilfish handoff when funded."""

    def __init__(
        self,
        config: Optional[PropRiskConfig] = None,
        state: Optional[PropPhaseState] = None,
        state_path: Optional[str | Path] = None,
    ) -> None:
        self.cfg = config or PropRiskConfig()
        self.rules: FirmRules = get_firm_rules(self.cfg.firm)
        self.state_path = Path(state_path) if state_path else None
        if state is not None:
            self.phase = state
        elif self.state_path and self.state_path.exists():
            self.phase = PropPhaseState.load(self.state_path)
        else:
            self.phase = PropPhaseState(
                starting_balance=self.cfg.starting_balance,
                daily_ref_5pm_ny=self.cfg.starting_balance,
            )

        # Refuse to reuse another firm's saved phase state.
        saved_firm = self.phase.firm or "blue_guardian"
        if self.phase.firm is not None:
            if saved_firm != self.cfg.firm:
                raise ValueError(
                    f"saved state belongs to firm '{saved_firm}', configured firm is '{self.cfg.firm}'; "
                    "use a separate state file for each account"
                )
        elif self.cfg.firm != "blue_guardian" and (
            state is not None or (self.state_path and self.state_path.exists())
        ):
            raise ValueError(
                f"saved legacy state belongs to Blue Guardian, configured firm is '{self.cfg.firm}'; "
                "use a separate state file for each account"
            )
        self.phase.firm = self.cfg.firm
        if self.rules.drawdown_type == "trailing_eod" and self.phase.trailing_floor_usd is None:
            self.phase.trailing_floor_usd = self.phase.starting_balance - self.cfg.static_max_loss_usd

        fl_cap = self.rules.funded_floating_cap_usd
        self.funded_lilfish = LilfishRiskEngine(
            LilfishRiskConfig(
                account_name=f"{self.cfg.account_name}_FUNDED_LILFISH",
                starting_balance=self.cfg.starting_balance,
                static_floor_usd=self.cfg.starting_balance - self.cfg.static_max_loss_usd,
                broker_daily_loss_usd=self.cfg.broker_daily_loss_usd,
                daily_stop_usd=self.rules.funded_daily_stop_usd,
                floating_cap_usd=fl_cap,
                open_risk_cap_usd=fl_cap - 10.0,
                floating_block_usd=fl_cap - 10.0,
                floating_flatten_usd=fl_cap - 5.0,
                daily_reset_tz=self.cfg.daily_reset_tz,
                daily_reset_hour=self.cfg.daily_reset_hour,
                daily_reset_minute=self.cfg.daily_reset_minute,
                min_hold_seconds=self.rules.funded_min_hold_seconds,
                drawdown_type="trailing_eod" if self.rules.drawdown_type == "trailing_eod" else "static",
                trailing_max_loss_usd=self.cfg.static_max_loss_usd,
            )
        )
        self._sync_funded_floor()

    @classmethod
    def from_account_profile(cls, name: str, acct: Dict[str, Any]) -> "PropPassRiskEngine":
        """Build an engine from one prop account entry in account_profiles.yaml."""
        cfg = config_from_account_profile(name, acct)
        eng = cls(cfg, state_path=acct.get("phase_state_file"))
        # First launch only: honour initial_stage if the profile starts beyond phase 1.
        if not (eng.state_path and eng.state_path.exists()):
            initial = acct.get("initial_stage", "phase1")
            if initial not in ("phase1", "phase2", "funded"):
                raise ValueError(f"invalid initial_stage {initial!r}")
            if initial != "phase1":
                eng.phase.stage = initial
        return eng

    def target_usd(self, stage: Optional[str] = None) -> Optional[float]:
        st = stage or self.phase.stage
        if st == "phase1":
            return self.cfg.phase1_target_usd
        if st == "phase2":
            return self.cfg.phase2_target_usd
        if st == "funded":
            return None
        raise ValueError(f"invalid stage {st!r}")

    def min_hold_seconds(self) -> int:
        """Pass this value to ManagedTrade.min_hold_seconds for each new trade."""
        if self.phase.stage == "funded":
            return self.rules.funded_min_hold_seconds
        return self.rules.challenge_min_hold_seconds

    def current_daily_limit(self) -> float:
        """Broker daily loss allowance for the current day."""
        pct = self.rules.daily_loss_pct_of_reference
        if pct is not None:
            return self.phase.daily_ref * pct
        return self.cfg.broker_daily_loss_usd

    def _daily_risk_cap(self) -> float:
        if self.rules.daily_loss_pct_of_reference is not None:
            limit = self.current_daily_limit()
            buffer = self.cfg.broker_daily_loss_usd - self.cfg.daily_risk_cap_usd
            return min(self.cfg.daily_risk_cap_usd, limit - max(0.0, buffer))
        return min(self.cfg.daily_risk_cap_usd, self.cfg.broker_daily_loss_usd)

    def current_floors(self) -> Tuple[float, float]:
        """Return (maximum-loss floor, daily loss floor)."""
        floor = self.phase.starting_balance - self.cfg.static_max_loss_usd
        if self.rules.drawdown_type == "trailing_eod" and self.phase.trailing_floor_usd is not None:
            floor = max(floor, self.phase.trailing_floor_usd)
        return floor, self.phase.daily_ref - self.current_daily_limit()

    def _sync_funded_floor(self) -> None:
        if self.rules.drawdown_type == "trailing_eod":
            floor, _ = self.current_floors()
            self.funded_lilfish.cfg = replace(
                self.funded_lilfish.cfg,
                static_floor_usd=floor,
                broker_daily_loss_usd=self.current_daily_limit(),
            )
            self.funded_lilfish.sync_managed_floor(floor)

    def _persist(self) -> None:
        if self.state_path:
            self.phase.save(self.state_path)

    def on_tick_or_bar(self, now_utc: datetime, balance: float, equity: float) -> bool:
        """Check the firm's daily reset and update phase completion. Returns True if reset occurred."""
        last_dt = datetime.fromisoformat(self.phase.last_reset_utc) if self.phase.last_reset_utc else None
        crossed, boundary_utc = has_crossed_daily_reset(
            last_dt, now_utc, self.cfg.daily_reset_tz, self.cfg.daily_reset_hour, self.cfg.daily_reset_minute
        )
        if crossed:
            self.phase.daily_ref_5pm_ny = max(balance, equity)
            self.phase.last_reset_utc = boundary_utc.isoformat()
            self.phase.today_closed_pnl_usd = 0.0
            self.phase.today_counted_profitable = False
            if self.rules.drawdown_type == "trailing_eod":
                current, _ = self.current_floors()
                self.phase.trailing_floor_usd = next_trailing_floor(
                    current, balance, equity, self.cfg.static_max_loss_usd
                )
                self._sync_funded_floor()
            self._persist()
        self._check_phase_completion(balance)
        return crossed

    def record_closed_trade(
        self, net_pnl_usd: float, new_balance: float, closed_at_utc: Optional[datetime] = None
    ) -> None:
        """Call whenever a trade closes on this account."""
        self.phase.today_closed_pnl_usd += net_pnl_usd
        if self.phase.stage == "funded" and self.rules.funded_consistency_pct is not None:
            ts = (closed_at_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
            day = ts.date().isoformat()
            self.phase.reward_daily_pnl[day] = self.phase.reward_daily_pnl.get(day, 0.0) + net_pnl_usd
        if (
            not self.phase.today_counted_profitable
            and self.phase.today_closed_pnl_usd >= self.cfg.min_profitable_day_usd
        ):
            self.phase.today_counted_profitable = True
            self.phase.profitable_days_ge_25 += 1
        self._check_phase_completion(new_balance)
        self._persist()

    def _check_phase_completion(self, balance: float) -> None:
        target = self.target_usd()
        if target is None:
            self.phase.phase_complete = False
            return
        if (
            balance >= self.phase.starting_balance + target
            and self.phase.profitable_days_ge_25 >= self.cfg.min_profitable_days
        ):
            self.phase.phase_complete = True

    def funded_reward_status(self) -> Dict[str, Any]:
        """Informational payout check. Does not block funded trading."""
        if self.phase.stage != "funded":
            return {"eligible": False, "reason": "not_funded"}
        days = self.phase.reward_daily_pnl
        total = sum(days.values())
        best = max(days.values(), default=0.0)
        qualifying = sum(1 for v in days.values() if v >= self.cfg.min_profitable_day_usd)
        limit = self.rules.funded_consistency_pct
        consistent = True if limit is None else (total > 0 and best < limit * total)
        return {
            "total_closed_pnl_usd": round(total, 2),
            "best_day_pnl_usd": round(best, 2),
            "qualifying_days": qualifying,
            "required_qualifying_days": self.rules.funded_min_profitable_days_per_reward,
            "consistency_limit": limit,
            "consistency_ok": consistent,
            "eligible": consistent and qualifying >= self.rules.funded_min_profitable_days_per_reward,
        }

    def record_reward_paid(self) -> None:
        """Call after a funded reward is paid to restart the reward-cycle counters."""
        self.phase.reward_daily_pnl = {}
        self._persist()

    def advance_stage(self, now_utc: Optional[datetime] = None, new_starting_balance: float = 5000.0) -> Stage:
        """Transition phase1 -> phase2 -> funded after broker issues next-stage credentials."""
        ts = (now_utc or datetime.now(timezone.utc)).isoformat()
        if self.phase.stage == "phase1":
            self.phase.stage = "phase2"
        elif self.phase.stage == "phase2":
            self.phase.stage = "funded"
            self.phase.funded_activated_utc = ts
        self.phase.starting_balance = new_starting_balance
        self.phase.daily_ref_5pm_ny = new_starting_balance
        self.phase.profitable_days_ge_25 = 0
        self.phase.today_closed_pnl_usd = 0.0
        self.phase.today_counted_profitable = False
        self.phase.phase_complete = False
        if self.rules.drawdown_type == "trailing_eod":
            # Each newly issued phase/funded account starts with a fresh trailing floor.
            self.phase.trailing_floor_usd = new_starting_balance - self.cfg.static_max_loss_usd
            self.phase.reward_daily_pnl = {}
            self._sync_funded_floor()
        self._persist()
        return self.phase.stage

    def active_strategy_profile(self) -> str:
        """Returns 'PROP_PASS_5MKT' during P1/P2, and 'LILFISH' once funded."""
        return "LILFISH" if self.phase.stage == "funded" else "PROP_PASS_5MKT"

    def active_strategy_ids(self, acct: Dict[str, Any]) -> list:
        """Return the strategy IDs to attach for the current stage."""
        if self.phase.stage == "funded":
            return list(acct.get("funded_strategy_ids", []))
        return list(acct.get("challenge_strategy_ids", acct.get("strategy_ids", [])))

    def check_floating_guard(
        self, balance: float, equity: float, open_positions: Tuple[PropOpenPosition, ...]
    ) -> FloatingGuardAction:
        if self.phase.stage == "funded":
            self._sync_funded_floor()
            lf_state = LilfishAccountState(
                balance=balance,
                equity=equity,
                daily_ref_equity=self.phase.daily_ref_5pm_ny,
                day_realized_pnl_usd=self.phase.today_closed_pnl_usd,
                open_orders=tuple(
                    OpenOrderRisk(p.symbol, p.strategy_id, p.risk_usd, p.floating_pnl_usd, p.is_pending)
                    for p in open_positions
                ),
            )
            return self.funded_lilfish.check_floating_guard(lf_state)

        floor_static, daily_floor = self.current_floors()
        fl = max(0.0, balance - equity)
        if equity <= floor_static + 15.0:
            return FloatingGuardAction("EMERGENCY_FLATTEN", round(fl, 2), f"near_static_floor_{floor_static:g}")
        if equity <= daily_floor + 15.0:
            return FloatingGuardAction(
                "EMERGENCY_FLATTEN", round(fl, 2), f"near_daily_limit_{self.current_daily_limit():g}"
            )
        cap = self.cfg.challenge_floating_cap_usd
        if cap is not None:
            open_pnl = sum(p.floating_pnl_usd for p in open_positions if not p.is_pending)
            fl = max(fl, -open_pnl, 0.0)
            if fl >= cap - 5.0:
                return FloatingGuardAction("EMERGENCY_FLATTEN", round(fl, 2), "challenge_floating_loss_flatten")
            if fl >= cap - 10.0:
                return FloatingGuardAction("BLOCK_NEW", round(fl, 2), "challenge_floating_loss_block")
        return FloatingGuardAction("OK", round(fl, 2), "ok")

    def evaluate_entry(
        self,
        balance: float,
        equity: float,
        open_positions: Tuple[PropOpenPosition, ...],
        symbol: str,
        strategy_id: str,
        entry_price: float,
        stop_price: float,
        direction: str,
        spec: SymbolSpec,
        trades_today_by_symbol: Optional[Dict[str, int]] = None,
    ) -> RiskDecision:
        if self.phase.stage == "funded":
            self._sync_funded_floor()
            lf_state = LilfishAccountState(
                balance=balance,
                equity=equity,
                daily_ref_equity=self.phase.daily_ref_5pm_ny,
                day_realized_pnl_usd=self.phase.today_closed_pnl_usd,
                open_orders=tuple(
                    OpenOrderRisk(p.symbol, p.strategy_id, p.risk_usd, p.floating_pnl_usd, p.is_pending)
                    for p in open_positions
                ),
                trades_today_by_symbol=trades_today_by_symbol or {},
            )
            return self.funded_lilfish.evaluate_entry(
                lf_state, symbol, strategy_id, entry_price, stop_price, direction, spec
            )

        sym = symbol.upper()
        self._check_phase_completion(balance)
        if self.phase.phase_complete:
            return RiskDecision(False, 0.0, 0.0, stop_price, 0.0, "phase_target_and_min_days_reached")

        stop_dist = abs(entry_price - stop_price)
        if entry_price <= 0 or stop_dist <= 0:
            return RiskDecision(False, 0.0, 0.0, stop_price, 0.0, "invalid_stop")
        stop_pct = stop_dist / entry_price

        if len(open_positions) >= self.cfg.max_open:
            return RiskDecision(False, 0.0, 0.0, stop_price, 0.0, "max_open_reached")
        if sum(1 for p in open_positions if p.symbol.upper() == sym) >= self.cfg.max_per_symbol:
            return RiskDecision(False, 0.0, 0.0, stop_price, 0.0, "max_per_symbol_reached")

        float_guard = self.cfg.challenge_floating_cap_usd is not None
        if float_guard:
            g = self.check_floating_guard(balance, equity, open_positions)
            if g.action != "OK":
                return RiskDecision(False, 0.0, 0.0, stop_price, 0.0, g.reason)

        floor_static, _ = self.current_floors()
        worst_open_pnl = sum(-1.05 * p.risk_usd for p in open_positions)
        worst_eq = balance + worst_open_pnl
        daily_cap = self._daily_risk_cap()
        budget_daily = (worst_eq - (self.phase.daily_ref_5pm_ny - daily_cap)) / 1.05
        if float_guard:
            # Also respect the current equity if open floating losses exceed this calculation.
            budget_daily = min(budget_daily, (min(worst_eq, equity) - (self.phase.daily_ref_5pm_ny - daily_cap)) / 1.05)
        if budget_daily < self.cfg.min_trade_risk_usd:
            return RiskDecision(False, 0.0, 0.0, stop_price, 0.0, "daily_risk_budget_exhausted")

        base_risk = R21_SIZING[self.cfg.mode][self.phase.stage]
        target_usd = self.target_usd()
        assert target_usd is not None
        rem_target = (self.phase.starting_balance + target_usd) - balance

        if rem_target <= 0 and self.phase.profitable_days_ge_25 < self.cfg.min_profitable_days:
            if self.phase.today_counted_profitable:
                return RiskDecision(False, 0.0, 0.0, stop_price, 0.0, "min_day_already_counted_today")
            rk = self.cfg.min_day_risk_usd
        else:
            rk = base_risk
            if rem_target > 0:
                rk = min(rk, max(self.cfg.min_day_risk_usd, rem_target * self.cfg.target_cap_mult))

        room_static = max(0.0, equity - floor_static - 5.0)
        if self.rules.drawdown_type == "trailing_eod":
            # Reserve room for all existing positions to hit their stops before reaching the trailing floor.
            room_static = min(room_static, max(0.0, (min(worst_eq, equity) - floor_static - 5.0) / 1.05))
        rk = min(rk, budget_daily, room_static)

        used_open = sum(max(0.0, p.risk_usd) for p in open_positions)
        open_cap = self.cfg.challenge_open_risk_cap_usd
        if float_guard:
            fc = float(self.cfg.challenge_floating_cap_usd) - 10.0
            open_cap = fc if open_cap is None else min(open_cap, fc)
        if open_cap is not None:
            rk = min(rk, open_cap - used_open)

        lev = self.rules.challenge_leverage.get(sym, spec.leverage)
        used_margin = sum(p.used_margin_usd for p in open_positions)
        free_margin = max(0.0, self.cfg.margin_cap_pct * equity - used_margin)
        max_rk_margin = free_margin * lev * stop_pct
        rk = min(rk, max_rk_margin)

        if rk < self.cfg.min_trade_risk_usd:
            return RiskDecision(False, 0.0, 0.0, stop_price, 0.0, "below_min_risk_after_caps")

        rk = round(rk, 2)
        lr: LotResult = calculate_lots(
            risk_usd=rk,
            entry_price=entry_price,
            stop_price=stop_price,
            direction=direction,
            spec=spec,
            max_min_lot_overshoot_pct=self.cfg.max_min_lot_overshoot_pct,
        )
        if not lr.allow:
            return RiskDecision(False, 0.0, 0.0, lr.adjusted_sl, lr.effective_risk_usd, lr.reason, lr.sl_was_adjusted)

        # Minimum-lot overshoot must not break a total open-risk cap.
        if open_cap is not None and used_open + lr.effective_risk_usd > open_cap + 1e-9:
            return RiskDecision(
                False, 0.0, 0.0, lr.adjusted_sl, lr.effective_risk_usd,
                "challenge_open_risk_cap_exceeded_after_lot_rounding", lr.sl_was_adjusted,
            )

        return RiskDecision(True, rk, lr.lots, lr.adjusted_sl, lr.effective_risk_usd, "ok", lr.sl_was_adjusted)


def config_from_account_profile(name: str, acct: Dict[str, Any]) -> PropRiskConfig:
    """Build PropRiskConfig from YAML. YAML firm rules must match the selected firm exactly."""
    firm = acct.get("firm")
    if not firm:
        raise ValueError(f"{name}: missing 'firm' (blue_guardian or aqua_2step_pro)")
    rules = get_firm_rules(firm)
    broker = acct.get("broker")
    if broker and str(broker).replace(" ", "").lower() != rules.broker.lower():
        raise ValueError(f"{name}: broker '{broker}' does not match firm '{firm}' ({rules.broker})")

    rc = dict(acct.get("risk_config") or {})
    if "firm" in rc and rc.pop("firm") != firm:
        raise ValueError(f"{name}: risk_config.firm differs from firm")

    base = PropRiskConfig(
        account_name=name,
        firm=firm,
        mode=rc.pop("mode", "winner"),
        starting_balance=float(rc.pop("starting_balance", acct.get("starting_balance_usd", 5000.0))),
    )
    if base.starting_balance != 5000.0 or float(acct.get("starting_balance_usd", 5000.0)) != 5000.0:
        raise ValueError(f"{name}: these firm profiles are defined for $5,000 accounts")

    # Optional stricter Aqua setting: apply the $100 floating rule during the challenge as well.
    enforce = rc.pop("enforce_floating_cap_in_challenge", False)
    if not isinstance(enforce, bool):
        raise ValueError(f"{name}: enforce_floating_cap_in_challenge must be true or false")

    for k, v in rc.items():
        if k not in _FROM_TABLE:
            raise ValueError(f"{name}: unknown risk_config field '{k}'")
        expected = getattr(base, k)
        if v != expected:
            raise ValueError(f"{name}: risk_config.{k}={v!r} conflicts with firm '{firm}' value {expected!r}")

    fc = dict(acct.get("funded_constraints") or {})
    funded_expected = {
        "min_hold_seconds": rules.funded_min_hold_seconds,
        "floating_cap_usd": rules.funded_floating_cap_usd,
        "daily_stop_usd": rules.funded_daily_stop_usd,
    }
    for k, v in fc.items():
        if k not in funded_expected or v != funded_expected[k]:
            raise ValueError(f"{name}: funded_constraints.{k}={v!r} conflicts with firm '{firm}'")

    if enforce:
        cap = rules.funded_floating_cap_usd
        base = replace(base, challenge_floating_cap_usd=cap, challenge_open_risk_cap_usd=cap - 10.0)
    return base
