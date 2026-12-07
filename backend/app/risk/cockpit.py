"""Challenge cockpit math: phase pace and a bootstrap pass probability.

The probability is a resample of the account's own closed R-multiples.
Fewer than eight trades returns no number. Paths that hit the profit
target before the daily-loss or max-drawdown line count as passes.
"""
from __future__ import annotations

import random
from typing import Any, Dict, List, Optional, Sequence


def required_daily(profit: float, target: Optional[float], days_left: Optional[int]) -> Optional[float]:
    if target is None or days_left is None or days_left <= 0:
        return None
    gap = float(target) - float(profit)
    if gap <= 0:
        return 0.0
    return gap / days_left


def next_stop(entry: float, current: float, sl: Optional[float], is_buy: bool,
              risk_distance: float, breakeven_r: Optional[float],
              trail_r: Optional[float]) -> Optional[float]:
    """A tighter stop, or None. Never loosens and never crosses the price."""
    if risk_distance <= 0 or current <= 0 or entry <= 0:
        return None
    profit = (current - entry) if is_buy else (entry - current)
    r_now = profit / risk_distance
    candidate = None
    if breakeven_r is not None and r_now + 1e-9 >= float(breakeven_r):
        candidate = float(entry)
    if trail_r is not None and r_now + 1e-9 >= float(breakeven_r or trail_r):
        dist = float(trail_r) * risk_distance
        trail = current - dist if is_buy else current + dist
        if candidate is None:
            candidate = trail
        elif is_buy and trail > candidate:
            candidate = trail
        elif not is_buy and trail < candidate:
            candidate = trail
    if candidate is None:
        return None
    if is_buy:
        if not (sl is None or candidate > float(sl) + 1e-9):
            return None
        if candidate >= current:
            return None
    else:
        if not (sl is None or candidate < float(sl) - 1e-9):
            return None
        if candidate <= current:
            return None
    return float(candidate)


def pass_probability(
    rs: Sequence[float],
    *,
    profit_r: float,
    target_r: Optional[float],
    daily_loss_r: float,
    max_loss_r: float,
    days: int = 20,
    trades_per_day: int = 3,
    paths: int = 2000,
    seed: int = 7,
) -> Dict[str, Any]:
    """Bootstrap. Units are R. A path passes when profit reaches the target
    without a day losing `daily_loss_r` or the path falling `max_loss_r`
    from its peak.
    """
    sample = [float(r) for r in rs if r is not None]
    if target_r is None or target_r <= 0:
        return {"probability": None, "paths": 0, "trades": len(sample),
                "reason": "no profit target on this phase"}
    if len(sample) < 8:
        return {"probability": None, "paths": 0, "trades": len(sample),
                "reason": "need at least 8 closed trades"}
    if days <= 0 or trades_per_day <= 0 or daily_loss_r <= 0 or max_loss_r <= 0:
        return {"probability": None, "paths": 0, "trades": len(sample),
                "reason": "limits are not usable"}
    rng = random.Random(seed)
    passed = 0
    n = min(int(paths), 5000)
    for _ in range(n):
        equity = float(profit_r)
        peak = equity
        ok = False
        ruined = False
        for _day in range(int(days)):
            day_r = 0.0
            for _t in range(int(trades_per_day)):
                day_r += sample[rng.randrange(len(sample))]
            if -day_r >= daily_loss_r:
                ruined = True
                break
            equity += day_r
            peak = max(peak, equity)
            if peak - equity >= max_loss_r:
                ruined = True
                break
            if equity >= target_r:
                ok = True
                break
        if ok and not ruined:
            passed += 1
    return {
        "probability": round(passed / n, 3),
        "paths": n,
        "trades": len(sample),
        "days": int(days),
        "reason": "",
    }


def one_r_usd(start_balance: float, risk_pct: float) -> Optional[float]:
    if start_balance <= 0 or risk_pct <= 0:
        return None
    return start_balance * risk_pct / 100.0
