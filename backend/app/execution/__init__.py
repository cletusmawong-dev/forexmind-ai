"""MT5 execution (VPS bridge).

The cloud backend never talks to MT5 directly - MT5's terminal is Windows-only.
Instead a tiny bridge service runs on the user's Windows VPS next to the MT5
terminal and exposes a token-protected HTTP API:

    GET  /health          terminal + account snapshot
    GET  /account         balance / equity / currency
    POST /execute         market order  {signal_id, symbol, direction, lots, sl, tp}
    GET  /positions       open positions
    POST /close           {ticket}
    GET  /deals?since=    deal history for W/L confirmation

Execution policy (user decision, 2026-09-14):
  * fully automatic on every qualifying signal (EXECUTION_MODE=mt5_bridge),
  * demo account first - never real money while unattended,
  * hard safety rails: kill switch, max trades/day, risk % cap per trade,
  * every failure degrades to "signal only" - execution never blocks the agent.

Real W/L: once the bridge is live, trade results are confirmed from actual
MT5 deal history (fills, spread, swap) instead of simulated candle tracking.
"""

# ---------------------------------------------------------------------------
# Lilfish + Prop package (owner 2026-12-31): persistent multi-account trade
# manager + launch self-check. The package's startup_self_check imports its
# siblings via top-level "risk.*" package paths, so make backend/app itself
# importable as a top-level root BEFORE importing it (no-ops when the app is
# launched with backend/app already on sys.path).
# ---------------------------------------------------------------------------
import os as _os
import sys as _sys

_APP_ROOT = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
if _APP_ROOT not in _sys.path:
    _sys.path.insert(0, _APP_ROOT)

from .startup_self_check import (  # noqa: E402,F401
    CheckItem,
    SelfCheckReport,
    run_startup_self_check,
)
from .trade_manager import (  # noqa: E402,F401
    GRACE_WINDOW_SEC,
    BrokerAdapter,
    ManagedTrade,
    Quote,
    TradeManager,
    is_within_grace_window,
    make_signal_id,
)

__all__ = [
    "CheckItem",
    "SelfCheckReport",
    "run_startup_self_check",
    "GRACE_WINDOW_SEC",
    "BrokerAdapter",
    "ManagedTrade",
    "Quote",
    "TradeManager",
    "is_within_grace_window",
    "make_signal_id",
]
