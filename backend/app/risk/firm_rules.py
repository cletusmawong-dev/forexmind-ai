"""Firm rules table for two-step prop challenges. Dollar values are for a $5,000 account.

Aqua values checked against official AquaFunded Help Center on 2026-12-30:
  https://www.aquafunded.com/help/cfds/models/2-step/2-step-pro
  https://www.aquafunded.com/help/cfds/general-rules/rules-glance
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Optional


BG_LEVERAGE = {
    "XAUUSD": 10.0,
    "XAGUSD": 10.0,
    "US100": 10.0,
    "NAS100": 10.0,
    "BTCUSD": 2.0,
    "USDJPY": 50.0,
    "EURUSD": 50.0,
    "GBPUSD": 50.0,
}

AQUA_CHALLENGE_LEVERAGE = {
    "XAUUSD": 20.0,
    "XAGUSD": 20.0,
    "US100": 20.0,
    "NAS100": 20.0,
    "BTCUSD": 2.0,
    "USDJPY": 100.0,
    "EURUSD": 100.0,
    "GBPUSD": 100.0,
}

R21_SIZING = {
    "winner":   {"phase1": 55.0, "phase2": 70.0, "funded": 15.0},
    "balanced": {"phase1": 50.0, "phase2": 65.0, "funded": 15.0},
    "safe":     {"phase1": 45.0, "phase2": 55.0, "funded": 15.0},
}


@dataclass(frozen=True)
class FirmRules:
    firm: str
    display_name: str
    broker: str
    phase1_target_usd: float
    phase2_target_usd: float
    static_max_loss_usd: float
    broker_daily_loss_usd: float
    daily_risk_cap_usd: float
    daily_reset_tz: str
    daily_reset_hour: int
    daily_reset_minute: int
    min_profitable_days: int
    min_profitable_day_usd: float
    challenge_floating_cap_usd: Optional[float]
    challenge_open_risk_cap_usd: Optional[float]
    funded_floating_cap_usd: float
    funded_daily_stop_usd: float
    challenge_min_hold_seconds: int
    funded_min_hold_seconds: int
    challenge_leverage: Dict[str, float]
    margin_cap_pct: float
    consistency_rule: str = "none"
    drawdown_type: str = "static"
    max_open: int = 5
    max_per_symbol: int = 1
    target_cap_mult: float = 0.80
    min_day_risk_usd: float = 35.0
    min_trade_risk_usd: float = 15.0
    max_min_lot_overshoot_pct: float = 0.20
    daily_loss_pct_of_reference: Optional[float] = None
    funded_consistency_pct: Optional[float] = None
    funded_min_profitable_days_per_reward: int = 0


_AQUA = FirmRules(
    firm="aqua_2step_pro",
    display_name="AquaFunded 2 Step Pro",
    broker="AquaFunded",
    phase1_target_usd=500.0,
    phase2_target_usd=250.0,
    static_max_loss_usd=500.0,          # 10%; trails at each 00:00 UTC reset
    broker_daily_loss_usd=250.0,
    daily_risk_cap_usd=225.0,           # $25 buffer below $250
    daily_reset_tz="UTC",
    daily_reset_hour=0,
    daily_reset_minute=0,
    min_profitable_days=0,              # 2 Step Pro has no minimum trading days in evaluation
    min_profitable_day_usd=25.0,
    challenge_floating_cap_usd=None,    # official WaveStop applies only when funded
    challenge_open_risk_cap_usd=225.0,  # bounded by the daily risk budget
    funded_floating_cap_usd=100.0,
    funded_daily_stop_usd=-150.0,
    challenge_min_hold_seconds=0,
    funded_min_hold_seconds=120,
    challenge_leverage=AQUA_CHALLENGE_LEVERAGE,
    margin_cap_pct=0.80,
    consistency_rule="funded rewards only: highest-profit day < 50% of total profit",
    drawdown_type="trailing_eod",
    daily_loss_pct_of_reference=0.05,
    funded_consistency_pct=0.50,
    funded_min_profitable_days_per_reward=3,
)

FIRM_RULES: Dict[str, FirmRules] = {
    "blue_guardian": FirmRules(
        firm="blue_guardian",
        display_name="Blue Guardian Standard 2-Step",
        broker="BlueGuardian",
        phase1_target_usd=400.0,
        phase2_target_usd=200.0,
        static_max_loss_usd=400.0,
        broker_daily_loss_usd=200.0,
        daily_risk_cap_usd=175.0,
        daily_reset_tz="America/New_York",
        daily_reset_hour=17,
        daily_reset_minute=0,
        min_profitable_days=3,
        min_profitable_day_usd=25.0,
        challenge_floating_cap_usd=None,
        challenge_open_risk_cap_usd=None,
        funded_floating_cap_usd=100.0,
        funded_daily_stop_usd=-120.0,
        challenge_min_hold_seconds=0,
        funded_min_hold_seconds=120,
        challenge_leverage=BG_LEVERAGE,
        margin_cap_pct=0.85,
    ),
    "aqua_2step_pro": _AQUA,
}


def get_firm_rules(firm: str) -> FirmRules:
    if firm not in FIRM_RULES:
        raise ValueError(f"unknown firm profile {firm!r}; expected one of {sorted(FIRM_RULES)}")
    return FIRM_RULES[firm]
