"""Strategy registry (SPEC §8, §12, §48).

Only registered strategies exist. The AI cannot invent strategies; a new
strategy is added by dropping a module in /strategies and registering it here,
after which it automatically appears in Strategy Manager, Signals, Analytics,
Journal and the Learning Lab.
"""
from __future__ import annotations

from typing import Any, Dict, Type

from .base import BaseStrategy, Candidate

# OWNER WIPE (2026-10-10): every strategy removed at the owner's explicit
# request ("clear all the strategies ... don't leave a single strategy
# there"). The registry is intentionally EMPTY: nothing is scanned, nothing
# generates signals, nothing can trade, and the Strategies screen shows no
# strategies. The strategy modules remain in the repo UNREGISTERED purely so
# historical signals / journal entries keep their meaning; they never run.
# ensure_strategy_docs() purges any strategy docs left in the database on
# every boot. Re-adding a strategy = registering its class here again.
#
# 2026-10-10, later the same day: the owner supplied TWO new gold strategy
# specifications (FOREXMIND H1 Trend Breakout + FOREXMIND Gold ORB) with the
# instruction "Implement these two Gold strategies as written." They are the
# only registered strategies. Per the specs' own rule 7 the docs are created
# PAUSED (see learning.versions.START_PAUSED) - activation is an explicit
# owner step after tests, historical validation and forward demo testing.
# OWNER WIPE 2 (2026-11-02), then the owner supplied strategies with
#   strategy_gold_ny_pullback Gold NY Pullback  15M XAUUSD-only 3R (LOCKED
#                             management plan, boots PAUSED per the guide)
#   strategy_gold_ny_orb      Gold NY ORB       15M XAUUSD-only 2R (LOCKED plan)
#   strategy_gold_asia_range_bo GOLDASIA        15M XAUUSD-only Asian-range
#                             breakout (LOCKED BE plan) - LIVE 2026-11-09
#
# OWNER WIPE 3 (2026-11-11): the owner removed ALL strategies again
# ("delete all the strategies and everything - I will give you new ones
# to put"). The registry is EMPTY: nothing is scanned, nothing trades,
# the Strategies screen shows nothing, and ensure_strategy_docs() purges
# every strategies/ + strategy_versions/ + version_events/ doc from the
# database on boot. Signal/journal history is NOT touched (plain strings).
# The six owner modules remain in the repo UNREGISTERED purely so their
# historical records keep their meaning; they never run. The account-level
# risk rules and locked-plan blocks keyed to those ids are inert (no
# registered id can match). Re-adding = registering the class here again.
from .strategy_mrms_scalper import MRMSScalper      # noqa: F401 (unregistered)
from .strategy_pullback_trend import PullbackInTrend  # noqa: F401
from .strategy_liquidity_sweep import LiquiditySweep  # noqa: F401
from .gold_ny_pullback import GoldNYPullbackStrategy  # noqa: F401
from .gold_ny_orb import GoldNYORBStrategy            # noqa: F401

# FINAL BOOK (owner package 2026-11-17, guide FOREXMIND_IMPLEMENTATION_GUIDE_FINAL.md):
# seven strategies replace the wiped book. GOLDCB5 replaces nothing (new);
# GOLDASIA is the SAME id as the old module - the owner's v1.1 (skip-NFP)
# file supersedes the old v1.0 per the package. The old six modules above
# stay UNREGISTERED so historical signals/journal keep their meaning.
from .gold_compression_bo_trail_5m import GoldCompressionBOTrail5MStrategy  # noqa: F401 (unregistered - wipe 4)
from .gold_asia_range_bo import GoldAsiaRangeBOStrategy
from .gold_ny_trendday_orb_trail import GoldNYTrendDayORBTrailStrategy
from .gold_box_bo import GoldBoxBOStrategy
from .usdjpy_prior_week_bo import USDJPYPriorWeekBOStrategy
from .fx_eod_trend_fade import FXEODTrendFadeStrategy
from .usdjpy_london_trend_cont import USDJPYLondonTrendContStrategy

# OWNER WIPE 4 (2026-12-28): the owner removed the entire FINAL BOOK to code
# a new strategy ("delete all the strategies ... I am coding a new one").
# The registry is intentionally EMPTY: nothing is scanned, nothing generates
# signals, nothing can trade. ensure_strategy_docs() purges every strategies/
# + strategy_versions/ + version_events/ doc from the database on boot;
# signal/journal history is NOT touched (plain strings). The seven FINAL BOOK
# modules stay imported-but-UNREGISTERED above purely so historical records
# keep their meaning; they never run. Re-adding = a registry entry below
# (or registering the NEW strategy the owner is coding).
# OWNER WIPE 5 (2026-12-30): the owner wiped the ENTIRE app (strategies +
# all signal/trade history) for an experiment. The experiment has arrived:
# the owner's Lilfish + Prop dual-account package (2026-12-31) registers NINE
# strategies across TWO accounts:
#   LILFISH   (Aqua Funded $5K 2-Step Pro live, trailing floor, cushion sizing)
#     strategy_us100_aplus_morning_k17   US100 M5 A+ Morning (k=1.7)
#     strategy_s2b_xau_usdjpy_h1_1to2    XAUUSD+USDJPY H1 pullback limit pure 1:2
#   PROP_PASS (Blue Guardian $5K Standard 2-Step challenge, 5-market playbook;
#              auto-switches to Lilfish rules when funded)
#     strategy_r16_gold_choch_30m        XAUUSD 30m CHoCH retest limit
#     strategy_r15_noise_us100           US100 M1 noise boundary (broker feed only)
#     strategy_r15_noise_btcusd          BTCUSD M1 noise boundary (broker feed only)
#     strategy_r3_tsmom_h1_limit_v2      XAU/US100/BTC H1 TSMOM limit
#     strategy_r3_rsi2_daily_v2          XAU/US100/BTC daily RSI2
#     strategy_dark_venus_fixed_h1_v2    XAU/US100/BTC/USDJPY H1 fixed (pkg adds USDJPY)
#     strategy_asian_bo_eurusd_bg2       EURUSD 15m Asian range London breakout
# All docs boot PAUSED (START_PAUSED); accounts start record_only until
# run_startup_self_check() is green, then the owner flips to live.
# Sizing and account-level risk are OWNED by the risk engines
# (risk/risk_engine_lilfish.py + risk/risk_engine_prop.py) driven by
# config/account_profiles.yaml - never by the legacy percent sizing.
from .us100_aplus_morning_k17 import US100APlusMorningK17
from .s2b_xau_usdjpy_h1_1to2 import S2BGoldUsdJpyH1Fixed1to2
from .r16_gold_choch_30m import GoldCHoCH30m
from .r15_noise_us100 import NoiseBoundaryUS100
from .r15_noise_btcusd import NoiseBoundaryBTCUSD
from .r3_tsmom_h1_limit_v2 import R3TsmomH1LimitV2
from .r3_rsi2_daily_v2 import R3Rsi2DailyV2
from .dark_venus_fixed_h1_v2 import DarkVenusFixedV2
from .asian_bo_eurusd_bg2 import AsianBreakoutEURUSD
# sizing helpers (unregistered - imported by engines/wiring, never scanned)
from .equity_sizing_v2 import *  # noqa: F401,F403
from .bg_challenge_sizer_bg2 import *  # noqa: F401,F403

OWNER_STRATEGY_IDS = frozenset({
    # LILFISH
    US100APlusMorningK17.id,
    S2BGoldUsdJpyH1Fixed1to2.id,
    # PROP_PASS
    GoldCHoCH30m.id,
    NoiseBoundaryUS100.id,
    NoiseBoundaryBTCUSD.id,
    R3TsmomH1LimitV2.id,
    R3Rsi2DailyV2.id,
    DarkVenusFixedV2.id,
    AsianBreakoutEURUSD.id,
})

STRATEGY_CLASSES: Dict[str, Type[BaseStrategy]] = {
    US100APlusMorningK17.id: US100APlusMorningK17,
    S2BGoldUsdJpyH1Fixed1to2.id: S2BGoldUsdJpyH1Fixed1to2,
    GoldCHoCH30m.id: GoldCHoCH30m,
    NoiseBoundaryUS100.id: NoiseBoundaryUS100,
    NoiseBoundaryBTCUSD.id: NoiseBoundaryBTCUSD,
    R3TsmomH1LimitV2.id: R3TsmomH1LimitV2,
    R3Rsi2DailyV2.id: R3Rsi2DailyV2,
    DarkVenusFixedV2.id: DarkVenusFixedV2,
    AsianBreakoutEURUSD.id: AsianBreakoutEURUSD,
}

_INSTANCES: Dict[str, BaseStrategy] = {}



def get_strategy(strategy_id: str) -> BaseStrategy:
    if strategy_id not in STRATEGY_CLASSES:
        raise KeyError(f"Unknown strategy '{strategy_id}'")
    if strategy_id not in _INSTANCES:
        _INSTANCES[strategy_id] = STRATEGY_CLASSES[strategy_id]()
    return _INSTANCES[strategy_id]


def all_strategies() -> Dict[str, BaseStrategy]:
    return {sid: get_strategy(sid) for sid in STRATEGY_CLASSES}


# ---------------------------------------------------------------------------
# Architecture (owner spec 2026-11-02): ONE strategy = ONE protected module.
# The registry is the ONLY door to existence; the state of a strategy lives
# in learning.versions.LIFECYCLE (never in the module); new rule logic is a
# NEW module + registry entry approved by a human - never an edit of a live
# file. Promotion doctrine: strategies/versions/README.md.
# ---------------------------------------------------------------------------


def manifest() -> Dict[str, Dict[str, Any]]:
    """id -> {module, class, version, state, executable} for every registered
    strategy. Lazy lifecycle import - learning.versions sits on top of this
    registry; importing it at module level would be circular."""
    from ..learning.versions import can_execute, lifecycle_of
    out: Dict[str, Dict[str, Any]] = {}
    for sid, cls in STRATEGY_CLASSES.items():
        out[sid] = {"module": cls.__module__, "class": cls.__name__,
                    "version": cls.version, "state": lifecycle_of(sid),
                    "executable": can_execute(sid)}
    return out


def strategies_by_state(state: str) -> Dict[str, BaseStrategy]:
    """All registered strategies currently in a lifecycle state
    (LIVE / SHADOW / RESEARCH / SLEEPING / RETIRED)."""
    return {sid: get_strategy(sid) for sid, m in manifest().items()
            if m["state"] == state}
