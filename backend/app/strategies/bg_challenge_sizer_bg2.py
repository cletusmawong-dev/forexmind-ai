"""Round 21 — Blue Guardian $5K Standard 2-Step 5-Market Sizing Engine (*_bg2.py).

Upgrades Round 20's 3-market sizer to the validated Round 21 5-market portfolio:
  - Markets: XAUUSD, US100 (NDX100), BTCUSD, USDJPY (DV H1), EURUSD (AsianBO M15)
  - Engines: COMB (R16 Gold 30m + R15 US100/BTC M15) + R3 + Dark Venus Fixed (incl. USDJPY) + AsianBO EURUSD
  - Portfolio caps: max 5 open total, max 1 open per symbol, hard $175 daily concurrent risk budget
  - Sizing modes:
      * winner   (Rec.) : Phase 1 = $55, Phase 2 = $70 (P2 Sprint), Funded = $15
                          Pre-2026: 44.0% <=42d / 61.1% overall (Med 31d) | 2026 OOS: 55.9% <=42d / 74.8% overall (Med 31d)
      * balanced        : Phase 1 = $50, Phase 2 = $65, Funded = $15
                          Pre-2026: 42.1% <=42d / 66.2% overall (Med 36d) | 2026 OOS: 46.2% <=42d / 65.0% overall (Med 31d)
      * safe            : Phase 1 = $45, Phase 2 = $55, Funded = $15
                          Pre-2026: 38.0% <=42d / 69.2% overall (Med 40d) | 2026 OOS: 44.1% <=42d / 82.5% overall (Med 40d)
  - Funded Guardian Shield (2% = $100 floating loss): $15/trade keeps 7-yr worst simultaneous float ~$40 (<<$100).
"""
from __future__ import annotations
from dataclasses import dataclass
from typing import Literal

Stage = Literal["phase1", "phase2", "funded"]
Mode = Literal["winner", "balanced", "safe"]

LEVERAGE = {
    "XAUUSD": 10.0,
    "XAGUSD": 10.0,
    "US100": 10.0,
    "NAS100": 10.0,
    "NDX100": 10.0,
    "BTCUSD": 2.0,
    "USDJPY": 50.0,
    "EURUSD": 50.0,
    "GBPUSD": 50.0,
    "AUDUSD": 50.0,
}

BASE_RISK_USD = {
    "winner":   {"phase1": 55.0, "phase2": 70.0, "funded": 15.0},
    "balanced": {"phase1": 50.0, "phase2": 65.0, "funded": 15.0},
    "safe":     {"phase1": 45.0, "phase2": 55.0, "funded": 15.0},
}

TARGETS_USD = {"phase1": 400.0, "phase2": 200.0, "funded": None}


@dataclass(frozen=True)
class OpenPosition:
    symbol: str
    risk_usd: float
    used_margin_usd: float


@dataclass(frozen=True)
class AccountState:
    stage: Stage
    balance: float
    equity: float
    daily_ref_5pm_ny: float          # max(balance, equity) at 5:00 PM America/New_York reset
    starting_balance: float = 5000.0
    profitable_days_ge_25: int = 0   # trading days with >= 0.5% ($25) closed profit
    today_already_ge_25: bool = False
    open_positions: tuple[OpenPosition, ...] = ()


@dataclass(frozen=True)
class SizingDecision:
    allow: bool
    risk_usd: float
    reason: str


def compute_bg2_risk(
    state: AccountState,
    symbol: str,
    entry_price: float,
    stop_price: float,
    mode: Mode = "winner",
    max_open: int = 5,
    max_per_sym: int = 1,
    daily_cap_usd: float = 175.0,
    target_cap_mult: float = 0.80,
    min_day_risk_usd: float = 35.0,
    min_trade_risk_usd: float = 15.0,
) -> SizingDecision:
    """Compute exact allowed dollar risk under Blue Guardian $5K Standard 2-Step rules (Round 21 5-Market)."""
    sym = symbol.upper()
    stop_dist = abs(entry_price - stop_price)
    if entry_price <= 0 or stop_dist <= 0:
        return SizingDecision(False, 0.0, "invalid_stop")
    stop_pct = stop_dist / entry_price

    if len(state.open_positions) >= max_open:
        return SizingDecision(False, 0.0, "max_open_reached")
    if sum(1 for p in state.open_positions if p.symbol.upper() == sym) >= max_per_sym:
        return SizingDecision(False, 0.0, "max_per_symbol_reached")

    floor_static = state.starting_balance - 400.0
    worst_open_pnl = sum(-1.05 * p.risk_usd for p in state.open_positions)
    worst_eq = state.balance + worst_open_pnl

    if state.stage == "funded":
        shield_budget = (85.0 - sum(1.05 * p.risk_usd for p in state.open_positions)) / 1.05
        budget_daily = min((worst_eq - (state.daily_ref_5pm_ny - daily_cap_usd)) / 1.05, shield_budget)
    else:
        budget_daily = (worst_eq - (state.daily_ref_5pm_ny - daily_cap_usd)) / 1.05

    if budget_daily < min_trade_risk_usd:
        return SizingDecision(False, 0.0, "daily_or_shield_budget_exhausted")

    base_risk = BASE_RISK_USD[mode][state.stage]
    target_usd = TARGETS_USD[state.stage]

    if target_usd is not None:
        rem_target = (state.starting_balance + target_usd) - state.balance
        if rem_target <= 0 and state.profitable_days_ge_25 < 3:
            if state.today_already_ge_25:
                return SizingDecision(False, 0.0, "min_day_already_counted_today")
            rk = min_day_risk_usd
        else:
            rk = base_risk
            if rem_target > 0:
                rk = min(rk, max(min_day_risk_usd, rem_target * target_cap_mult))
    else:
        rk = base_risk

    room_static = max(0.0, state.equity - floor_static - 5.0)
    rk = min(rk, budget_daily, room_static)

    lev = LEVERAGE.get(sym, 50.0)
    used_margin = sum(p.used_margin_usd for p in state.open_positions)
    free_margin = max(0.0, 0.85 * state.equity - used_margin)
    max_rk_margin = free_margin * lev * stop_pct
    rk = min(rk, max_rk_margin)

    if rk < min_trade_risk_usd:
        return SizingDecision(False, 0.0, "below_min_risk_after_caps")

    return SizingDecision(True, round(rk, 2), "ok")


if __name__ == "__main__":
    s_p1 = AccountState("phase1", 5000.0, 5000.0, 5000.0)
    assert compute_bg2_risk(s_p1, "EURUSD", 1.0850, 1.0820).risk_usd == 55.0
    s_p2 = AccountState("phase2", 5000.0, 5000.0, 5000.0)
    assert compute_bg2_risk(s_p2, "USDJPY", 155.00, 154.20).risk_usd == 70.0
    s_p2_near = AccountState("phase2", 5150.0, 5150.0, 5150.0, profitable_days_ge_25=3)
    assert compute_bg2_risk(s_p2_near, "XAUUSD", 2650.0, 2635.0).risk_usd == 40.0
    s_fd = AccountState("funded", 5000.0, 5000.0, 5000.0)
    assert compute_bg2_risk(s_fd, "XAUUSD", 2650.0, 2635.0).risk_usd == 15.0
    print("All bg_challenge_sizer_bg2.py self-tests PASSED!")
