"""Per-strategy ACCOUNT-LEVEL risk rules (owner gold-pair implementation
guide 2026-11-02, section 5).

The guide is explicit: these rules "can't live inside the strategies. The
strategies don't see P&L, and both must share one counter." They live here
as data scoped by strategy id, so the strategy modules stay exactly as the
owner delivered them.

GOLD PAIR (strategy_gold_ny_pullback + strategy_gold_ny_orb):
  risk_usd                    75.0  1.5% of the $5k starting balance
  risk_halving_at_target_frac 0.7   equity >= start + 70% of the profit
                                    target -> risk halves ($75 -> $37.50)
  max_open_positions          1     ignore new signals while one is open
  max_spread_usd              0.50  skip entry above (research used 0.35)
  soft_stop_group             gold_ny  ONE daily counter shared by the pair
  daily_soft_stop_usd         150.0 no new entries after the pair's day
                                    P&L <= -$150 ...
  daily_max_losses            2     ... or 2 losing trades

The locked management plans (fixed SL, single TP, bar-count time exit,
no partials/BE/trail/AI) live in the trade manager
(aimanager.engine._GOLD_LOCKED_IDS + _gold_locked_manage). Entry refusals
from these gates are loud (EXECUTION_SKIPPED + Telegram) per the standing
missed-trade rule.

Unknown strategies get an empty rule set = the standard platform path
($50 dollar setting, Universal ladder) - nothing here touches them.
"""
from __future__ import annotations

from typing import Any, Dict, List

GOLD_NY_GROUP = "gold_ny"
GOLD_ASIA_GROUP = "gold_asia"
# GOLDASIA guide section 6: ONE open gold position at a time across the gold
# strategies (shared lock, not per-strategy) so the book never stacks the
# Aqua -$200/-$500 walls with concurrent gold breakouts.
GOLD_LOCK_GROUP = "gold_xau"

# FINAL BOOK (owner guide FOREXMIND_IMPLEMENTATION_GUIDE_FINAL.md 2026-11-17,
# section 4): one account-level preset the owner picked - BALANCED phase 1.
#   risk_usd 87.50 (1.75% of $5k) for every core leg; FXFADE + UJ-LTC take
#   HALF via their signals' risk_weight 0.5 (guide section 5 item 4).
#   boost: x1.5 once profit >= $120 (30% of the phase-1 target).
#   daily_max_losses 2: ACCOUNT-WIDE (stop new entries after 2 losing exits).
#   The open-risk gate (section 4.3) lives in execution/mt5.py and applies to
#   every registered strategy; it is always on, both presets, both phases.
STRATEGY_RISK_RULES: Dict[str, Dict[str, Any]] = {
    "strategy_gold_compression_bo_trail_5m": {
        "risk_usd": 87.5, "risk_weight": 1.0,
        "boost_after_profit_usd": 120.0, "boost_mult": 1.5,
        "daily_max_losses": 2,
        "max_spread_usd": 0.50,
        "scan_bars": 30000,   # 5M feed: D1 SMA200 needs ~30k 5M bars (guide section 2)
    },
    "strategy_gold_asia_range_bo": {
        "risk_usd": 87.5, "risk_weight": 1.0,
        "boost_after_profit_usd": 120.0, "boost_mult": 1.5,
        "daily_max_losses": 2,
        "max_spread_usd": 0.50,
        "scan_bars": 12000,   # D1 SMA200 regime (guide section 2)
    },
    "strategy_gold_ny_trendday_orb_trail": {
        "risk_usd": 87.5, "risk_weight": 1.0,
        "boost_after_profit_usd": 120.0, "boost_mult": 1.5,
        "daily_max_losses": 2,
        "max_spread_usd": 0.50,
        "scan_bars": 12000,
    },
    "strategy_gold_box_bo": {
        "risk_usd": 87.5, "risk_weight": 1.0,
        "boost_after_profit_usd": 120.0, "boost_mult": 1.5,
        "daily_max_losses": 2,
        "max_spread_usd": 0.50,
        "scan_bars": 12000,
    },
    "strategy_usdjpy_prior_week_bo": {
        "risk_usd": 87.5, "risk_weight": 1.0,
        "boost_after_profit_usd": 120.0, "boost_mult": 1.5,
        "daily_max_losses": 2,
        "max_spread_usd": 0.030,
        "scan_bars": 12000,
    },
    "strategy_fx_eod_trend_fade": {
        "risk_usd": 87.5, "risk_weight": 0.5,   # HALF book risk (guide section 3.6)
        "boost_after_profit_usd": 120.0, "boost_mult": 1.5,
        "daily_max_losses": 2,
        "max_spread_usd_by_market": {          # guide section 3.6 spread guards
            "EURUSD": 0.00024, "GBPUSD": 0.00030, "USDJPY": 0.030},
        "scan_bars": 12000,
    },
    "strategy_usdjpy_london_trend_cont": {
        "risk_usd": 87.5, "risk_weight": 0.5,   # HALF book risk (guide section 3.7)
        "boost_after_profit_usd": 120.0, "boost_mult": 1.5,
        "daily_max_losses": 2,
        "max_spread_usd": 0.030,
        "scan_bars": 4000,    # D1 ATR14 only (guide section 3.7)
    },

    # ---- NEW BOOK v2 (owner IMPLEMENTATION_GUIDE-2.md 2026-12-28) ----
    # risk_usd_by_market/reduced feed equity_sizing_v2 via the sizing hook;
    # session windows live inside the modules (locked-backtest parity).
    "strategy_r16_gold_choch_30m": {
        "max_spread_usd": 0.60, "scan_bars": 20000, "risk_usd": 30,
        "strategy_group": "combined",
        "risk_usd_by_market": {"XAUUSD": 30.0},
        "reduced_risk_usd_by_market": {"XAUUSD": 30.0},
    },
    "strategy_r15_noise_us100": {
        "max_spread_usd": 3.0, "scan_bars": 45000, "risk_usd": 30,
        "strategy_group": "combined",
        "risk_usd_by_market": {"US100": 30.0},
        "reduced_risk_usd_by_market": {"US100": 30.0},
    },
    "strategy_r15_noise_btcusd": {
        "max_spread_usd": 100.0, "scan_bars": 45000, "risk_usd": 30,
        "strategy_group": "combined",
        "risk_usd_by_market": {"BTCUSD": 30.0},
        "reduced_risk_usd_by_market": {"BTCUSD": 30.0},
    },
    "strategy_r3_tsmom_h1_limit_v2": {
        "max_spread_usd": {"XAUUSD": 0.60, "US100": 3.0, "BTCUSD": 100.0},
        "scan_bars": 6000, "risk_usd": 30, "strategy_group": "r3_v2",
        "risk_usd_by_market": {"XAUUSD": 30.0, "US100": 30.0, "BTCUSD": 30.0},
        "reduced_risk_usd_by_market": {"XAUUSD": 7.5, "US100": 7.5, "BTCUSD": 7.5},
    },
    "strategy_r3_rsi2_daily_v2": {
        "max_spread_usd": {"XAUUSD": 0.60, "US100": 3.0, "BTCUSD": 100.0},
        "scan_bars": 600, "risk_usd": 30, "strategy_group": "r3_v2",
        "risk_usd_by_market": {"XAUUSD": 30.0, "US100": 30.0, "BTCUSD": 30.0},
        "reduced_risk_usd_by_market": {"XAUUSD": 7.5, "US100": 7.5, "BTCUSD": 7.5},
    },
    "strategy_dark_venus_fixed_h1_v2": {
        "max_spread_usd": {"XAUUSD": 0.60, "US100": 3.0, "BTCUSD": 100.0},
        "scan_bars": 4000, "risk_usd": 30, "strategy_group": "dark_venus_v2",
        "risk_usd_by_market": {"XAUUSD": 30.0, "US100": 30.0, "BTCUSD": 30.0},
        "reduced_risk_usd_by_market": {"XAUUSD": 7.5, "US100": 7.5, "BTCUSD": 7.5},
    },
}


# The bridge serves MT5 bars stamped in the BROKER'S SERVER time (Aqua
# runs UTC+2 winter / UTC+3 summer), while the gold guides define every
# session in UTC (GOLDASIA guide section 8: "convert to UTC upstream").
# These strategies read the label index directly, so the scan engine
# injects server_utc_offset_hours (the guide-sanctioned parameter) from
# the live bridge clock - dynamic, so EU DST changes need no redeploy.
SERVER_TZ_IDS = frozenset({
    "strategy_gold_compression_bo_trail_5m",
    "strategy_gold_asia_range_bo",
    "strategy_gold_ny_trendday_orb_trail",
    "strategy_gold_box_bo",
    "strategy_usdjpy_prior_week_bo",
    "strategy_fx_eod_trend_fade",
    "strategy_usdjpy_london_trend_cont",
})


def rules_for(strategy_id) -> Dict[str, Any]:
    """Account-level rule set for a strategy (empty = standard path)."""
    return dict(STRATEGY_RISK_RULES.get(strategy_id or "", {}) or {})


def ids_for_group(group: str) -> List[str]:
    """Every strategy sharing a soft-stop counter (they see the same day)."""
    return [sid for sid, r in STRATEGY_RISK_RULES.items()
            if r.get("soft_stop_group") == group]


def ids_for_lock_group(group: str) -> List[str]:
    """Every strategy sharing a one-open-position lock (GOLDASIA guide §6)."""
    return [sid for sid, r in STRATEGY_RISK_RULES.items()
            if r.get("position_lock_group") == group]


def halve_if_in_profit_protect(risk_usd: float, equity: float,
                               start_balance: float, profit_target_pct: float,
                               frac: float) -> float:
    """Guide section 5: once equity >= start + frac*target, risk halves.
    Returns the (possibly halved) risk in USD."""
    try:
        risk_usd = float(risk_usd)
        if (start_balance and profit_target_pct and frac
                and equity >= float(start_balance)
                * (1.0 + float(frac) * float(profit_target_pct) / 100.0)):
            return risk_usd / 2.0
    except Exception:
        pass
    return risk_usd


# PORTFOLIO RULES (owner IMPLEMENTATION_GUIDE-2.md section 3) - enforced by
# the central risk engine (execution/mt5.py), never inside strategy modules.
# NEW BOOK v2 identities (IMPLEMENTATION_GUIDE-2.md 2026-12-28): the three
# strategies = six module ids; R3 shares one curve, DV has its own.
NEW_BOOK_IDS = frozenset({
    "strategy_r16_gold_choch_30m", "strategy_r15_noise_us100",
    "strategy_r15_noise_btcusd", "strategy_r3_tsmom_h1_limit_v2",
    "strategy_r3_rsi2_daily_v2", "strategy_dark_venus_fixed_h1_v2",
})
R3_V2_GROUP = frozenset({"strategy_r3_tsmom_h1_limit_v2", "strategy_r3_rsi2_daily_v2"})
DARK_VENUS_V2_GROUP = frozenset({"strategy_dark_venus_fixed_h1_v2"})
R16_R15_BASE_RISK = 30.0   # 1R for the equity-curve sizing math

PORTFOLIO_RULES: Dict[str, Any] = {
    "max_open_trades": 2,                 # open positions + pending entry orders
    "max_open_risk_usd": 60.0,            # sum of INITIAL risk of open + pending
    "max_per_symbol": 1,                  # across ALL strategies, pending included
    "max_open_by_group": {"combined": 2, "r3_v2": 2, "dark_venus_v2": 2},
    "daily_stop_usd": -60.0,              # UTC-day realized net P/L across the three
    "floating_loss_limit_usd": 100.0,
    "broker_daily_loss_usd": 250.0,
    "static_min_equity_usd": 4500.0,
    "dark_venus_daily_stop_r": -3.0,
    "simultaneous_priority": ["combined", "r3_v2", "dark_venus_v2"],
}
