# Merge into backend/app/strategies/__init__.py.
# Six modules implement three trading strategies. Register only these.
from typing import Dict, Type

from .base import BaseStrategy
from .r16_gold_choch_30m import GoldCHoCH30m
from .r15_noise_us100 import NoiseBoundaryUS100
from .r15_noise_btcusd import NoiseBoundaryBTCUSD
from .r3_tsmom_h1_limit_v2 import R3TsmomH1LimitV2
from .r3_rsi2_daily_v2 import R3Rsi2DailyV2
from .dark_venus_fixed_h1_v2 import DarkVenusFixedV2

OWNER_STRATEGY_IDS = frozenset({
    GoldCHoCH30m.id,
    NoiseBoundaryUS100.id,
    NoiseBoundaryBTCUSD.id,
    R3TsmomH1LimitV2.id,
    R3Rsi2DailyV2.id,
    DarkVenusFixedV2.id,
})

STRATEGY_CLASSES: Dict[str, Type[BaseStrategy]] = {
    GoldCHoCH30m.id: GoldCHoCH30m,
    NoiseBoundaryUS100.id: NoiseBoundaryUS100,
    NoiseBoundaryBTCUSD.id: NoiseBoundaryBTCUSD,
    R3TsmomH1LimitV2.id: R3TsmomH1LimitV2,
    R3Rsi2DailyV2.id: R3Rsi2DailyV2,
    DarkVenusFixedV2.id: DarkVenusFixedV2,
}

# Keep paused until integration tests pass; then activate on DEMO only.
START_PAUSED = OWNER_STRATEGY_IDS
