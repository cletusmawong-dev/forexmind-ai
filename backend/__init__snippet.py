# Drop-in registration block for backend/app/strategies/__init__.py
# Registers all 9 strategy modules across both accounts (2 Lilfish + 7 Blue Guardian Prop Pass).
from typing import Dict, Type

from .base import BaseStrategy
# --- Account 1: LILFISH (Aqua Funded $5K + BG Funded post-pass) ---
from .us100_aplus_morning_k17 import US100APlusMorningK17
from .s2b_xau_usdjpy_h1_1to2 import S2BGoldUsdJpyH1Fixed1to2
# --- Account 2: PROP_PASS (Blue Guardian $5K 2-Step 5-Market Playbook) ---
from .r16_gold_choch_30m import GoldCHoCH30m
from .r15_noise_us100 import NoiseBoundaryUS100
from .r15_noise_btcusd import NoiseBoundaryBTCUSD
from .r3_tsmom_h1_limit_v2 import R3TsmomH1LimitV2
from .r3_rsi2_daily_v2 import R3Rsi2DailyV2
from .dark_venus_fixed_h1_v2 import DarkVenusFixedV2
from .asian_bo_eurusd_bg2 import AsianBreakoutEURUSD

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

# Start paused on first boot until startup_self_check() is green, then activate per account_profiles.yaml
START_PAUSED = OWNER_STRATEGY_IDS
