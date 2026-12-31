"""
Lilfish Leg B — S2-B XAUUSD + USDJPY H1 Z-Momentum Pullback-Limit (PURE fixed 1:2, NO BE).

Source: round25_freq/step4_s2_zmom_portfolio_opt.py & step5_r25_final_2026_demo_test.py
        (sim_zmom_pb with sl_m=2.5, tp_r=2.0, be_tr=0.0)

Rules (strictly causal, zero lookahead)
---------------------------------------
* Markets: XAUUSD, USDJPY. Timeframe: 1H (UTC bar open timestamps).
* Daily Bias: previous completed UTC D1 close > D1 EMA(20, adjust=False) for BUY;
  < D1 EMA(20) for SELL.
* Volatility Regime: H1 ATR(14) >= 0.90 * H1 ATR(50) (both simple rolling mean of true range).
* Signal Window: bar-open UTC hour in [6, 18] inclusive (06:00-18:00 UTC).
* Momentum Trigger: 10-bar Z-score = (close - close.shift(10)) / (ATR14 * sqrt(10))
  BUY if bias == +1 and z10 > +1.1; SELL if bias == -1 and z10 < -1.1.
* Entry: LIMIT order 0.50 * ATR(14) pullback from signal bar close:
  BUY limit = close - 0.50 * ATR(14); SELL limit = close + 0.50 * ATR(14).
  Cancel unfilled limit order after 6 hours (limit_expiry_hours = 6).
* Stop & Target: SL = limit_price -/+ 2.50 * ATR(14); TP = limit_price +/- 2.0 * risk (fixed 1:2).
  PURE set-and-forget: NO breakeven move, NO trailing stop.
* Time Exit: close any still-open position after 120 hours (5 days).
* Frequency Guard: max 1 filled trade per symbol per UTC day; max 1 open trade per symbol.
"""
from __future__ import annotations

from datetime import timedelta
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


class S2BGoldUsdJpyH1Fixed1to2(BaseStrategy):
    # ---------------- IDENTITY ----------------
    id = "strategy_s2b_xau_usdjpy_h1_1to2"
    name = "S2-B XAUUSD+USDJPY H1 Z-Mom Pullback (Pure Fixed 1:2)"
    short_name = "S2B-H1-1TO2"
    description = (
        "XAUUSD & USDJPY H1 momentum pullback limit strategy. Daily close vs D1 EMA(20) trend filter, "
        "H1 ATR(14) >= 0.90*ATR(50) volatility filter, 10-bar Z-score > 1.1 / < -1.1 during 06:00-18:00 UTC. "
        "Limit entry 0.50*ATR(14) pullback (6h expiry), SL 2.50*ATR(14), fixed 2.0R TP, no breakeven, 120h max hold."
    )
    version = "1.0"
    markets = ["XAUUSD", "USDJPY"]
    timeframes = ["1H"]
    min_bars = 600  # >= 25 trading days of H1 bars for D1 EMA(20) + H1 ATR(50)

    # ---------------- LOCKED PARAMS ----------------
    base_params: Dict[str, Any] = {
        "d1_ema_span": 20,
        "atr_fast": 14,
        "atr_slow": 50,
        "vol_ratio_min": 0.90,
        "z_lookback": 10,
        "z_threshold": 1.1,
        "hour_start_utc": 6,
        "hour_end_utc": 18,
        "pullback_atr": 0.50,
        "sl_atr": 2.50,
        "tp_r": 2.0,
        "limit_expiry_hours": 6,
        "max_hold_hours": 120,
    }
    experiment_variables: Dict[str, Any] = {
        "z_threshold": {"type": "float", "min": 0.8, "max": 1.6},
        "pullback_atr": {"type": "float", "min": 0.25, "max": 0.85},
        "sl_atr": {"type": "float", "min": 1.5, "max": 3.0},
        "tp_r": {"type": "float", "min": 1.5, "max": 3.0},
    }

    # (1) INDICATORS — strictly causal, zero lookahead
    def compute(self, df: pd.DataFrame, params: Dict[str, Any]) -> Dict[str, Any]:
        idx = _utc_index(df)
        o = df["open"].to_numpy(dtype=float)
        h = df["high"].to_numpy(dtype=float)
        l = df["low"].to_numpy(dtype=float)
        c = df["close"].to_numpy(dtype=float)
        n = len(c)

        # Daily trend filter: previous completed UTC D1 close vs D1 EMA(20, adjust=False)
        d1_src = pd.DataFrame({"open": o, "high": h, "low": l, "close": c}, index=idx)
        d1 = d1_src.resample("1D").agg(
            {"open": "first", "high": "max", "low": "min", "close": "last"}
        ).dropna()
        d1["ema20"] = d1["close"].ewm(span=int(params["d1_ema_span"]), adjust=False).mean()
        d1_c_prev = d1["close"].shift(1)
        d1_e_prev = d1["ema20"].shift(1)
        d1_bias_map: Dict[Any, int] = {}
        for ts_d, cv_d, ev_d in zip(d1.index, d1_c_prev.to_numpy(), d1_e_prev.to_numpy()):
            if np.isfinite(cv_d) and np.isfinite(ev_d):
                d1_bias_map[ts_d.date()] = 1 if cv_d > ev_d else -1

        # H1 True Range, simple rolling ATR(14) & ATR(50), 10-bar Z-score
        prev_c = np.roll(c, 1)
        tr = np.maximum(h - l, np.maximum(np.abs(h - prev_c), np.abs(l - prev_c)))
        tr[0] = h[0] - l[0]
        atr_fast = pd.Series(tr, index=df.index).rolling(int(params["atr_fast"])).mean().to_numpy()
        atr_slow = pd.Series(tr, index=df.index).rolling(int(params["atr_slow"])).mean().to_numpy()

        z_lb = int(params["z_lookback"])
        c_shift = np.roll(c, z_lb)
        z10 = (c - c_shift) / np.maximum(atr_fast * np.sqrt(float(z_lb)), 1e-12)
        z10[:z_lb] = np.nan

        dates = idx.date
        uhr = idx.hour.to_numpy()
        d1_bias = np.array([d1_bias_map.get(d, 0) for d in dates], dtype=np.int8)

        vol_min = float(params["vol_ratio_min"])
        z_thr = float(params["z_threshold"])
        h_start = int(params["hour_start_utc"])
        h_end = int(params["hour_end_utc"])

        sig_dir = np.zeros(n, dtype=np.int8)
        for i in range(max(int(params["atr_slow"]), z_lb), n):
            if uhr[i] < h_start or uhr[i] > h_end:
                continue
            af, asl = atr_fast[i], atr_slow[i]
            if not (np.isfinite(af) and np.isfinite(asl) and af > 0 and af >= vol_min * asl):
                continue
            if not np.isfinite(z10[i]):
                continue
            if d1_bias[i] == 1 and z10[i] > z_thr:
                sig_dir[i] = 1
            elif d1_bias[i] == -1 and z10[i] < -z_thr:
                sig_dir[i] = -1

        return {
            "idx": idx,
            "atr14": pd.Series(atr_fast, index=df.index),
            "atr50": pd.Series(atr_slow, index=df.index),
            "z10": pd.Series(z10, index=df.index),
            "d1_bias": pd.Series(d1_bias, index=df.index),
            "sig_dir": pd.Series(sig_dir, index=df.index),
        }

    # (2) ENTRY RULE — closed H1 bar momentum burst in D1 trend direction
    def detect_on_bar(self, state: Dict[str, Any], i: int) -> Optional[Dict[str, Any]]:
        sd = int(state["sig_dir"].iloc[i])
        if sd == 1:
            return {"direction": "BUY", "i": i}
        if sd == -1:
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
        tps = self.calculate_targets(rk["entry"], rk["risk"], direction, params)
        checks, analysis = self.explain_signal(state, i, direction, params, {})

        bar_ts = state["idx"][i]
        # Bar open = bar_ts, bar close = bar_ts + 1h; limit valid for 6 hours after bar close
        valid_from = bar_ts + timedelta(hours=1)
        expires_at = valid_from + timedelta(hours=int(params["limit_expiry_hours"]))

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
            rr_primary=float(params["tp_r"]),
            score=80,
            score_components={"s2b_h1_zmom_pullback": 80.0},
            checks=checks,
            analysis=analysis,
            params=dict(params),
            params_version=self.version,
            extra={
                "order_type": "LIMIT",
                "limit_price": rk["entry"],
                "limit_valid_from_utc": valid_from.isoformat(),
                "limit_expires_utc": expires_at.isoformat(),
                "cancel_if_sl_touched": False,
                "trade_mgmt": {
                    "be_trigger_r": None,
                    "be_lock_r": None,
                    "max_hold_hours": int(params["max_hold_hours"]),
                    "max_trades_per_symbol_per_day": 1,
                },
            },
            metadata={
                "source": "lilfish_r25_s2b_pure_1to2",
                "order_type": "LIMIT",
                "limit_price": rk["entry"],
                "limit_valid_from_utc": valid_from.isoformat(),
                "limit_expires_utc": expires_at.isoformat(),
                "max_hold_hours": int(params["max_hold_hours"]),
            },
        )

    # (4) STOP & LIMIT ENTRY RULE — limit 0.50*ATR14 pullback, SL 2.50*ATR14
    def calculate_risk(
        self, df: pd.DataFrame, state: Dict[str, Any], i: int, direction: str, params: Dict[str, Any]
    ) -> Dict[str, float]:
        close_px = float(df["close"].iloc[i])
        atr14 = float(state["atr14"].iloc[i])
        if not (np.isfinite(atr14) and atr14 > 0):
            return {"entry": close_px, "sl": close_px, "risk": 0.0}
        sign = 1.0 if direction == "BUY" else -1.0
        limit_px = close_px - sign * float(params["pullback_atr"]) * atr14
        risk = float(params["sl_atr"]) * atr14
        sl = limit_px - sign * risk
        if limit_px <= 0 or sl <= 0 or risk <= 0:
            return {"entry": limit_px, "sl": sl, "risk": 0.0}
        return {"entry": limit_px, "sl": sl, "risk": risk}

    # (5) TARGET LADDER — pure fixed 2.0R
    def calculate_targets(
        self, entry: float, risk: float, direction: str, params: Dict[str, Any]
    ) -> List[float]:
        sign = 1.0 if direction == "BUY" else -1.0
        return [entry + sign * risk * float(params["tp_r"])]

    # (6) REASONING — observable conditions only
    def explain_signal(
        self, state: Dict[str, Any], i: int, direction: str, params: Dict[str, Any], extra: Dict[str, Any]
    ):
        a14 = float(state["atr14"].iloc[i])
        a50 = float(state["atr50"].iloc[i])
        z10 = float(state["z10"].iloc[i])
        bias = int(state["d1_bias"].iloc[i])
        checks = [
            {
                "label": "Daily EMA(20) bias",
                "ok": (bias == 1 and direction == "BUY") or (bias == -1 and direction == "SELL"),
                "detail": f"d1_bias={bias}",
            },
            {
                "label": "Volatility ATR14 >= 0.90*ATR50",
                "ok": bool(a14 >= float(params["vol_ratio_min"]) * a50),
                "detail": f"atr14={a14:.5g} atr50={a50:.5g} ratio={a14/max(a50,1e-12):.2f}",
            },
            {
                "label": "H1 Z-score(10) momentum",
                "ok": abs(z10) > float(params["z_threshold"]),
                "detail": f"z10={z10:+.2f} thr=+/-{params['z_threshold']}",
            },
        ]
        analysis = (
            f"S2-B {direction} pullback limit: z10={z10:+.2f} with D1 EMA20 bias={bias}, "
            f"limit at -{params['pullback_atr']}x ATR14 (6h expiry), SL {params['sl_atr']}x ATR14, "
            f"pure fixed {params['tp_r']}R TP (no BE, {params['max_hold_hours']}h max hold)."
        )
        return checks, analysis

    # (7) BACKTEST SUPPORT
    def tp_rrs(self, params: Dict[str, Any]) -> List[float]:
        return [float(params["tp_r"])]
