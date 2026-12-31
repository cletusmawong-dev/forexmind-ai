"""
Round 21 — Asian-Range London Breakout (EURUSD M15) (*_bg2.py).
Fixed to exact ForexMind AI BaseStrategy / Candidate contract.

Orthogonal FX sleeve for Blue Guardian 5-market Prop Pass playbook:
  - Pre-2026 (2020-2025): 946 trades (3.02/wk), WR 46.0%, PF 1.18, Exp +0.084R
  - 2026 OOS            : 150 trades (2.92/wk), WR 57.3%, PF 1.70, Exp +0.236R

Rules
-----
* Market: EURUSD (1:50 FX leverage). Timeframe: 15M (UTC bar open timestamps).
* Asian Range: high and low of completed M15 bars in 00:00-06:45 UTC (requires >= 8 bars).
* Trend Filter: previous completed UTC D1 close > D1 EMA(20) for longs; < D1 EMA(20) for shorts.
* Entry Window: 07:00-11:45 UTC (max 1 entry per UTC day).
  - BUY if M15 close > Asian high and close > D1 EMA(20). SL = Asian low, TP = entry + 2.0 * (Asian high - Asian low).
  - SELL if M15 close < Asian low and close < D1 EMA(20). SL = Asian high, TP = entry - 2.0 * (Asian high - Asian low).
* Minimum range guard: skip if Asian range <= 0.0004 (4 pips).
* Time Exit: TRADE MANAGER MUST flatten any open position at 16:00 UTC.
"""
from __future__ import annotations

from datetime import datetime, time, timezone
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

from .base import BaseStrategy, Candidate


def _utc_index(df: pd.DataFrame) -> pd.DatetimeIndex:
    idx = df.index
    if not isinstance(idx, pd.DatetimeIndex):
        for col in ("time", "datetime", "timestamp", "dt"):
            if col in df.columns:
                idx = pd.DatetimeIndex(pd.to_datetime(df[col], utc=True))
                break
        else:
            raise ValueError("strategy needs a DatetimeIndex (bar open time, UTC)")
    idx = pd.DatetimeIndex(idx)
    return (idx.tz_localize("UTC") if idx.tz is None else idx.tz_convert("UTC"))


class AsianBreakoutEURUSD(BaseStrategy):
    # ---------------- IDENTITY ----------------
    id = "strategy_asian_bo_eurusd_bg2"
    name = "Asian-Range London Breakout (EURUSD M15, D1 EMA20)"
    short_name = "ABO-EURUSD-M15"
    description = (
        "EURUSD M15: measure 00:00-06:45 UTC Asian range; during 07:00-11:45 UTC enter market on first close "
        "above Asian high (if close > D1 EMA20) or below Asian low (if close < D1 EMA20). SL at opposite Asian "
        "range boundary, TP at 2.0 * Asian range, flat at 16:00 UTC. Max 1 trade/day."
    )
    version = "1.0"
    markets = ["EURUSD"]
    timeframes = ["15M"]
    min_bars = 2000

    # ---------------- LOCKED PARAMS ----------------
    base_params: Dict[str, Any] = {
        "asia_start_hour_utc": 0,
        "asia_end_hour_utc": 7,
        "entry_end_hour_utc": 12,
        "flat_hour_utc": 16,
        "d1_ema_span": 20,
        "tp_r": 2.0,
        "min_range_px": 0.0004,
        "min_asia_bars": 8,
    }
    experiment_variables: Dict[str, Any] = {
        "d1_ema_span": {"type": "int", "min": 10, "max": 50},
        "tp_r": {"type": "float", "min": 1.5, "max": 3.0},
        "entry_end_hour_utc": {"type": "int", "min": 10, "max": 14},
    }

    # (1) INDICATORS — strictly causal, zero lookahead
    def compute(self, df: pd.DataFrame, params: Dict[str, Any]) -> Dict[str, Any]:
        idx = _utc_index(df)
        x = pd.DataFrame(
            {k: df[k].to_numpy(float) for k in ("open", "high", "low", "close")},
            index=idx,
        )
        d1 = x["close"].resample("1D").last().dropna()
        d1_ema = d1.ewm(span=int(params["d1_ema_span"]), adjust=False).mean().shift(1)
        d1_ema_map = {d.date(): float(v) for d, v in d1_ema.items() if np.isfinite(v)}

        n = len(x)
        sdir = np.zeros(n, dtype=np.int8)
        sl_arr = np.full(n, np.nan, dtype=float)
        tp_arr = np.full(n, np.nan, dtype=float)
        rng_arr = np.full(n, np.nan, dtype=float)
        ema_arr = np.full(n, np.nan, dtype=float)

        dates = idx.date
        hrs = idx.hour.to_numpy()
        hi = x["high"].to_numpy()
        lo = x["low"].to_numpy()
        cl = x["close"].to_numpy()

        a_start = int(params["asia_start_hour_utc"])
        a_end = int(params["asia_end_hour_utc"])
        e_end = int(params["entry_end_hour_utc"])
        min_bars_a = int(params["min_asia_bars"])
        min_rng = float(params["min_range_px"])
        tp_r = float(params["tp_r"])

        uniq_dates, first_pos = np.unique(dates, return_index=True)
        order = np.argsort(first_pos)
        for k_ord in range(len(order)):
            d = uniq_dates[order[k_ord]]
            ema_v = d1_ema_map.get(d)
            if ema_v is None:
                continue
            p0 = first_pos[order[k_ord]]
            p1 = first_pos[order[k_ord + 1]] if k_ord + 1 < len(order) else n
            asia_mask = (hrs[p0:p1] >= a_start) & (hrs[p0:p1] < a_end)
            if int(asia_mask.sum()) < min_bars_a:
                continue
            ah = float(hi[p0:p1][asia_mask].max())
            al = float(lo[p0:p1][asia_mask].min())
            rng = ah - al
            if rng <= min_rng:
                continue
            for i in range(p0, p1):
                ema_arr[i] = ema_v
                if hrs[i] < a_end:
                    continue
                if hrs[i] >= e_end:
                    break
                if cl[i] > ah and cl[i] > ema_v:
                    sdir[i] = 1
                    sl_arr[i] = al
                    tp_arr[i] = cl[i] + tp_r * rng
                    rng_arr[i] = rng
                    break
                if cl[i] < al and cl[i] < ema_v:
                    sdir[i] = -1
                    sl_arr[i] = ah
                    tp_arr[i] = cl[i] - tp_r * rng
                    rng_arr[i] = rng
                    break

        return {
            "idx": idx,
            "sdir": pd.Series(sdir, index=df.index),
            "sl": pd.Series(sl_arr, index=df.index),
            "tp": pd.Series(tp_arr, index=df.index),
            "rng": pd.Series(rng_arr, index=df.index),
            "ema": pd.Series(ema_arr, index=df.index),
            "close": pd.Series(cl, index=df.index),
        }

    # (2) ENTRY RULE
    def detect_on_bar(self, state: Dict[str, Any], i: int) -> Optional[Dict[str, Any]]:
        d = int(state["sdir"].iloc[i])
        if d == 1:
            return {"direction": "BUY", "i": i}
        if d == -1:
            return {"direction": "SELL", "i": i}
        return None

    # (3) ASSEMBLE THE SIGNAL
    def build_candidate(
        self,
        state: Dict[str, Any],
        i: int,
        event: Dict[str, Any],
        df: pd.DataFrame,
        market: str,
        timeframe: str,
        params: Dict[str, Any],
        higher_frames: Any,
        score_context: Any,
    ) -> Optional[Candidate]:
        direction = event["direction"]
        rk = self.calculate_risk(df, state, i, direction, params)
        if rk["risk"] <= 0:
            return None
        tp = float(state["tp"].iloc[i])
        if not np.isfinite(tp):
            return None
        if (direction == "BUY" and tp <= rk["entry"]) or (direction == "SELL" and tp >= rk["entry"]):
            return None
        tps = [tp]
        checks, analysis = self.explain_signal(state, i, direction, params, {})
        bar_ts = state["idx"][i]
        flat_utc = datetime.combine(
            bar_ts.date(), time(int(params["flat_hour_utc"]), 0), tzinfo=timezone.utc
        ).isoformat()
        return Candidate(
            strategy_id=self.id,
            market=market,
            timeframe=timeframe,
            direction=direction,
            candle_time=bar_ts.isoformat(),
            entry=rk["entry"],
            entry_zone=[rk["entry"], rk["entry"]],
            sl=rk["sl"],
            tps=tps,
            risk=rk["risk"],
            rr_primary=abs(tp - rk["entry"]) / rk["risk"],
            score=70,
            score_components={"asian_range_breakout": 70.0},
            checks=checks,
            analysis=analysis,
            params=dict(params),
            params_version=self.version,
            extra={
                "order_type": "MARKET",
                "flat_time_utc": flat_utc,
                "asia_range": float(state["rng"].iloc[i]),
                "trade_mgmt": {
                    "flat_time_utc": flat_utc,
                    "flat_hour_utc": int(params["flat_hour_utc"]),
                    "max_trades_per_day": 1,
                },
            },
            metadata={
                "source": "round21_bg2_asian_bo_eurusd",
                "order_type": "MARKET",
                "flat_time_utc": flat_utc,
            },
        )

    # (4) STOP RULE
    def calculate_risk(
        self, df: pd.DataFrame, state: Dict[str, Any], i: int, direction: str, params: Dict[str, Any]
    ) -> Dict[str, float]:
        entry = float(state["close"].iloc[i])
        sl = float(state["sl"].iloc[i])
        if not (np.isfinite(entry) and np.isfinite(sl)):
            return {"entry": entry, "sl": sl, "risk": 0.0}
        risk = (entry - sl) if direction == "BUY" else (sl - entry)
        if risk <= 0:
            return {"entry": entry, "sl": sl, "risk": 0.0}
        return {"entry": entry, "sl": sl, "risk": risk}

    # (5) TARGET LADDER
    def calculate_targets(
        self, entry: float, risk: float, direction: str, params: Dict[str, Any]
    ) -> List[float]:
        sign = 1.0 if direction == "BUY" else -1.0
        return [entry + sign * risk * float(params["tp_r"])]

    # (6) REASONING
    def explain_signal(
        self, state: Dict[str, Any], i: int, direction: str, params: Dict[str, Any], extra: Dict[str, Any]
    ):
        rng = float(state["rng"].iloc[i])
        ema = float(state["ema"].iloc[i])
        checks = [
            {
                "label": "Asian range breakout (07:00-11:45 UTC)",
                "ok": True,
                "detail": f"dir={direction} asia_range={rng:.5f}",
            },
            {
                "label": "Daily EMA(20) filter",
                "ok": np.isfinite(ema),
                "detail": f"d1_ema20={ema:.5f}",
            },
        ]
        analysis = (
            f"EURUSD M15 Asian-Range London Breakout {direction}: range={rng:.5f}, "
            f"aligned with D1 EMA({params['d1_ema_span']}), flat at {params['flat_hour_utc']}:00 UTC."
        )
        return checks, analysis

    # (7) BACKTEST SUPPORT
    def tp_rrs(self, params: Dict[str, Any]) -> List[float]:
        return [float(params["tp_r"])]
