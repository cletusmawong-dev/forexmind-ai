"""
Lot-size calculator for ForexMind AI with broker contract specs and stop-level recomputation.

Fixes two production bugs:
  1. Recomputes lot size AFTER any broker minimum stops_level adjustment (so pushed stops
     never silently inflate dollar risk above the account's allowed risk).
  2. Always rounds DOWN to broker lot_step and skips the trade if broker lot_min would
     exceed the target dollar risk by more than max_min_lot_overshoot_pct (default 20%).
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class SymbolSpec:
    symbol: str                    # canonical ForexMind symbol (e.g. "US100", "XAUUSD")
    broker_symbol: str             # MT5 broker symbol (e.g. "NAS100", "XAUUSD")
    tick_size: float               # minimum price increment (e.g. 0.01)
    tick_value: float              # USD P/L per 1.0 lot per 1 tick_size move
    contract_size: float           # units per 1.0 lot (e.g. 100 for XAUUSD, 10 for US100, 100000 for FX)
    lot_min: float = 0.01
    lot_max: float = 100.0
    lot_step: float = 0.01
    stops_level_px: float = 0.0    # broker minimum stop distance in price units
    freeze_level_px: float = 0.0
    leverage: float = 50.0


@dataclass(frozen=True)
class LotResult:
    allow: bool
    lots: float
    adjusted_sl: float
    effective_risk_usd: float
    reason: str
    sl_was_adjusted: bool = False
    estimated_margin_usd: float = 0.0


def _round_down_step(val: float, step: float) -> float:
    if step <= 0:
        return val
    steps = math.floor((val / step) + 1e-12)
    decimals = max(0, -int(math.floor(math.log10(step)))) if step < 1 else 0
    return round(steps * step, decimals)


def estimate_margin_usd(
    lots: float, entry_price: float, spec: SymbolSpec
) -> float:
    """Conservative notional margin estimate in USD."""
    sym = spec.symbol.upper()
    if spec.leverage <= 0:
        return 0.0
    if sym.startswith("USD") and len(sym) == 6:
        notional_usd = lots * spec.contract_size
    else:
        notional_usd = lots * spec.contract_size * entry_price
    return notional_usd / spec.leverage


def calculate_lots(
    risk_usd: float,
    entry_price: float,
    stop_price: float,
    direction: str,
    spec: SymbolSpec,
    max_min_lot_overshoot_pct: float = 0.20,
    stop_level_safety_mult: float = 1.15,
) -> LotResult:
    """Compute exact MT5 lot size from dollar risk, recomputing after broker stop-level fit."""
    if risk_usd <= 0 or entry_price <= 0 or stop_price <= 0:
        return LotResult(False, 0.0, stop_price, 0.0, "invalid_inputs")
    if spec.tick_size <= 0 or spec.tick_value <= 0 or spec.lot_step <= 0:
        return LotResult(False, 0.0, stop_price, 0.0, "invalid_symbol_spec")

    d = direction.upper()
    if d not in ("BUY", "SELL"):
        return LotResult(False, 0.0, stop_price, 0.0, "invalid_direction")

    raw_dist = (entry_price - stop_price) if d == "BUY" else (stop_price - entry_price)
    if raw_dist <= 0:
        return LotResult(False, 0.0, stop_price, 0.0, "stop_on_wrong_side")

    min_stop_dist = max(spec.stops_level_px, spec.freeze_level_px) * stop_level_safety_mult
    sl_adjusted = False
    adj_sl = stop_price
    eff_dist = raw_dist
    if min_stop_dist > 0 and raw_dist < min_stop_dist:
        eff_dist = min_stop_dist
        adj_sl = (entry_price - eff_dist) if d == "BUY" else (entry_price + eff_dist)
        sl_adjusted = True

    loss_per_lot = (eff_dist / spec.tick_size) * spec.tick_value
    if loss_per_lot <= 0:
        return LotResult(False, 0.0, adj_sl, 0.0, "zero_loss_per_lot", sl_adjusted)

    raw_lots = risk_usd / loss_per_lot
    lots = _round_down_step(raw_lots, spec.lot_step)

    if lots < spec.lot_min:
        min_lot_risk = spec.lot_min * loss_per_lot
        if min_lot_risk <= risk_usd * (1.0 + max_min_lot_overshoot_pct + 1e-9):
            lots = spec.lot_min
        else:
            return LotResult(
                False,
                0.0,
                adj_sl,
                round(min_lot_risk, 2),
                f"min_lot_exceeds_risk_by_gt_{int(max_min_lot_overshoot_pct*100)}pct",
                sl_adjusted,
            )

    if lots > spec.lot_max:
        lots = _round_down_step(spec.lot_max, spec.lot_step)

    eff_risk = round(lots * loss_per_lot, 2)
    margin = round(estimate_margin_usd(lots, entry_price, spec), 2)
    return LotResult(True, lots, adj_sl, eff_risk, "ok", sl_adjusted, margin)


DEFAULT_SYMBOL_SPECS = {
    "XAUUSD": SymbolSpec("XAUUSD", "XAUUSD", tick_size=0.01, tick_value=1.00, contract_size=100.0, lot_min=0.01, lot_step=0.01, stops_level_px=0.20, leverage=10.0),
    "US100":  SymbolSpec("US100",  "NAS100", tick_size=0.01, tick_value=0.10, contract_size=10.0,  lot_min=0.01, lot_step=0.01, stops_level_px=1.50, leverage=10.0),
    "BTCUSD": SymbolSpec("BTCUSD", "BTCUSD", tick_size=0.01, tick_value=0.01, contract_size=1.0,   lot_min=0.01, lot_step=0.01, stops_level_px=0.05, leverage=2.0),
    "EURUSD": SymbolSpec("EURUSD", "EURUSD", tick_size=0.00001, tick_value=1.00, contract_size=100000.0, lot_min=0.01, lot_step=0.01, stops_level_px=0.0001, leverage=50.0),
    "USDJPY": SymbolSpec("USDJPY", "USDJPY", tick_size=0.001, tick_value=0.65, contract_size=100000.0, lot_min=0.01, lot_step=0.01, stops_level_px=0.01, leverage=50.0),
}
