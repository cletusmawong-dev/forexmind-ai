"""Round 19 drawdown-sizing helpers (shared by the *_v2 ForexMind modules).

R3 v2  : ACTUAL equity curve. equity = cumulative sum of the strategy's closed trades in R,
         where R is measured in units of the base risk (1R = $30) AFTER sizing.
         If equity < average of the last 10 equity points (after each close) -> risk x0.25.
DV v2  : SHADOW equity curve. shadow = cumulative sum of the strategy's closed trades in
         FULL-SIZE R (each trade's result divided by the size multiplier it was given).
         If shadow < average of the last 20 shadow points -> risk x0.25.
Both   : portfolio-wide across XAUUSD + US100 + BTCUSD, closed trades only, in closing order.
         Fewer closed trades than the lookback -> full size. Entries/exits are unchanged.
"""
from __future__ import annotations
from typing import Iterable, List


def _curve(rs: Iterable[float]) -> List[float]:
    eq, out = 0.0, []
    for r in rs:
        eq += float(r)
        out.append(eq)
    return out


def r3_v2_size(closed_actual_r: Iterable[float], lookback: int = 10, reduced: float = 0.25) -> float:
    """closed_actual_r: R results (sized, 1R = $30 base) of R3's closed trades, oldest first."""
    c = _curve(closed_actual_r)
    if len(c) < lookback:
        return 1.0
    return reduced if c[-1] < sum(c[-lookback:]) / lookback else 1.0


def dv_v2_size(closed_full_size_r: Iterable[float], lookback: int = 20, reduced: float = 0.25) -> float:
    """closed_full_size_r: full-size R results of Dark Venus Fixed closed trades, oldest first."""
    c = _curve(closed_full_size_r)
    if len(c) < lookback:
        return 1.0
    return reduced if c[-1] < sum(c[-lookback:]) / lookback else 1.0



# Strategy groups: both R3 modules share one curve.
R3_IDS = frozenset({"strategy_r3_tsmom_h1_limit_v2", "strategy_r3_rsi2_daily_v2"})
DV_IDS = frozenset({"strategy_dark_venus_fixed_h1_v2"})
COMBINED_IDS = frozenset({
    "strategy_r16_gold_choch_30m", "strategy_r15_noise_us100", "strategy_r15_noise_btcusd"
})


def risk_for_candidate(strategy_id: str, market: str, closed_trades: Iterable[dict]) -> float:
    """Return dollar risk for a new order on ONE account.

    Each closed_trades record must contain:
      strategy_id, closed_at (UTC), net_pnl_usd, risk_usd (initial dollar risk),
      size_multiplier (1.0 or 0.25, saved when the order was placed).
    Pass only fully closed trades of this account. Partial closes are not separate records.
    """
    if market not in ("XAUUSD", "US100", "BTCUSD"):
        raise ValueError(f"Unsupported market: {market}")
    base = 30.0
    if strategy_id in COMBINED_IDS:
        allowed = {
            "strategy_r16_gold_choch_30m": "XAUUSD",
            "strategy_r15_noise_us100": "US100",
            "strategy_r15_noise_btcusd": "BTCUSD",
        }
        if allowed[strategy_id] != market:
            raise ValueError(f"{strategy_id} does not trade {market}")
        return base
    if strategy_id in R3_IDS:
        group = R3_IDS
    elif strategy_id in DV_IDS:
        group = DV_IDS
    else:
        raise ValueError(f"Unknown strategy: {strategy_id}")

    hist = sorted((t for t in closed_trades if t["strategy_id"] in group),
                  key=lambda t: t["closed_at"])
    if strategy_id in R3_IDS:
        values = [float(t["net_pnl_usd"]) / base for t in hist]
        return base * r3_v2_size(values)
    values = []
    for t in hist:
        risk = float(t["risk_usd"])
        if risk <= 0:
            raise ValueError("Closed trade must store its initial risk_usd")
        values.append(float(t["net_pnl_usd"]) / risk)
    return base * dv_v2_size(values)
