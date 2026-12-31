"""
Lilfish Leg A — US100 M5 A+ Morning Noise-Boundary Momentum (k=1.7, 09:45-12:00 NY).

Source: round24_manual_tv/step5_r24_final_oos_eval.py (sim_us100_nb, A1 Morning k=1.7)
Validated:
  - Pre-2026 (2020-2025): ~1.58 trades/wk, WR ~60%, PF ~1.70
  - 2026 OOS            : ~1.6 trades/wk, PF ~1.55+

Rules (strictly causal, zero lookahead)
---------------------------------------
* Market: US100 (cash index CFD — NEVER QQQ proxy). Timeframe: 5M (UTC bar open timestamps).
* Session: New York cash session (09:30-15:55 America/New_York, DST-aware via zoneinfo).
* Noise Envelope: causal 14-session rolling mean of |close / session_open - 1| per 15-min
  time-of-day bucket (committed at the end of each 15-min bucket; requires >= 10 prior sessions).
  Upper = max(NY_open, prev_D1_close) * (1 + 1.7 * sigma)
  Lower = min(NY_open, prev_D1_close) * (1 - 1.7 * sigma)
* Entry Window: 09:45-12:00 NY (M5 bars with bar-open smin in [15, 145], i.e. bar closes
  09:50-12:00 NY). Max 1 trade per NY session.
* Signal: first closed M5 bar in the window with close > Upper (BUY) or close < Lower (SELL).
  Market order at next bar open.
* Initial Stop: session cumulative tick-volume VWAP -/+ 0.10 * prior D1 ATR(14).
* Target / Trade Management (enforced by trade_manager.py):
  - No fixed TP (tps = [], time-managed EOD runner).
  - BE-Lock: when price reaches +0.75R, move SL to +0.15R.
  - EOD Flat: close any open position at 15:55 America/New_York (DST-aware).
"""
from __future__ import annotations

from datetime import datetime, time, timezone
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from .base import BaseStrategy, Candidate

NY_TZ = ZoneInfo("America/New_York")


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


def _eod_flat_utc_iso(bar_ts_utc: pd.Timestamp, flat_hhmm: str = "15:55") -> str:
    hh, mm = (int(x) for x in flat_hhmm.split(":"))
    local_d = bar_ts_utc.tz_convert(NY_TZ).date()
    dt_ny = datetime.combine(local_d, time(hh, mm), tzinfo=NY_TZ)
    return dt_ny.astimezone(timezone.utc).isoformat()


class US100APlusMorningK17(BaseStrategy):
    # ---------------- IDENTITY ----------------
    id = "strategy_us100_aplus_morning_k17"
    name = "US100 M5 A+ Morning Noise-Boundary (k=1.7, 09:45-12:00 NY)"
    short_name = "US100-M5-AM"
    description = (
        "US100 M5 NY morning momentum breakout (09:45-12:00 America/New_York, DST-aware). "
        "Causal 14-session time-of-day 15m noise band (k=1.7) anchored at max/min(NY open, prior D1 close). "
        "Stop at session VWAP -/+ 0.10x prior D1 ATR(14). BE-Lock at +0.75R -> +0.15R, flat 15:55 NY. Max 1/day."
    )
    version = "1.0"
    markets = ["US100"]
    timeframes = ["5M"]
    min_bars = 1600  # ~15+ sessions of M5 bars for causal 14-session sigma & D1 ATR(14)

    # ---------------- LOCKED PARAMS ----------------
    base_params: Dict[str, Any] = {
        "k_mult": 1.7,
        "lookback_sessions": 14,
        "min_history_sessions": 10,
        "vwap_buf_atr": 0.10,
        "be_trigger_r": 0.75,
        "be_lock_r": 0.15,
        "entry_start_min": 15,   # 09:45 NY bar open (closes 09:50 NY)
        "entry_end_min": 145,    # 11:55 NY bar open (closes 12:00 NY)
        "eod_flat_min": 385,     # 15:55 NY
        "eod_flat_ny": "15:55",
    }
    experiment_variables: Dict[str, Any] = {
        "k_mult": {"type": "float", "min": 1.3, "max": 2.1},
        "vwap_buf_atr": {"type": "float", "min": 0.05, "max": 0.20},
        "be_trigger_r": {"type": "float", "min": 0.50, "max": 1.25},
        "be_lock_r": {"type": "float", "min": 0.00, "max": 0.25},
    }

    # (1) INDICATORS — strictly causal, zero lookahead
    def compute(self, df: pd.DataFrame, params: Dict[str, Any]) -> Dict[str, Any]:
        idx = _utc_index(df)
        local = idx.tz_convert(NY_TZ)
        smin = (local.hour * 60 + local.minute) - (9 * 60 + 30)
        sdates = local.date
        n = len(df)

        o = df["open"].to_numpy(dtype=float)
        h = df["high"].to_numpy(dtype=float)
        l = df["low"].to_numpy(dtype=float)
        c = df["close"].to_numpy(dtype=float)
        if "volume" in df.columns:
            v = df["volume"].to_numpy(dtype=float)
            v = np.where(np.isfinite(v) & (v > 0), v, 1e-6)
        else:
            v = np.ones(n, dtype=float)

        # Prior completed UTC D1 ATR(14) and prior D1 close (strictly shifted by 1 day)
        d1_src = pd.DataFrame({"open": o, "high": h, "low": l, "close": c}, index=idx)
        d1 = d1_src.resample("1D").agg(
            {"open": "first", "high": "max", "low": "min", "close": "last"}
        ).dropna()
        pc = d1["close"].shift(1)
        tr = pd.concat(
            [d1["high"] - d1["low"], (d1["high"] - pc).abs(), (d1["low"] - pc).abs()],
            axis=1,
        ).max(axis=1)
        d1["atr14"] = tr.rolling(14).mean()
        d1_prev = d1[["atr14", "close"]].shift(1)
        d1_prev.index = d1_prev.index.date
        atr_map = d1_prev["atr14"].to_dict()
        pdc_map = d1_prev["close"].to_dict()

        d_atr = np.array([atr_map.get(d, np.nan) for d in sdates], dtype=float)
        prev_c = np.array([pdc_map.get(d, np.nan) for d in sdates], dtype=float)

        lb_days = int(params["lookback_sessions"])
        min_hist = int(params["min_history_sessions"])
        k_mult = float(params["k_mult"])
        start_m = int(params["entry_start_min"])
        end_m = int(params["entry_end_min"])
        eod_m = int(params["eod_flat_min"])

        ub = np.full(n, np.nan, dtype=float)
        lb = np.full(n, np.nan, dtype=float)
        vwap = np.full(n, np.nan, dtype=float)
        sig_arr = np.full(n, np.nan, dtype=float)
        first_break = np.zeros(n, dtype=np.int8)

        hist_ret: Dict[int, List[float]] = {}
        cur_d = None
        op0 = np.nan
        cpv = 0.0
        cv = 0.0
        triggered_today = False
        day_bucket_vals: Dict[int, float] = {}
        valid_session = False

        for i in range(n):
            d = sdates[i]
            sm = int(smin[i])
            if d != cur_d:
                for bk, val in day_bucket_vals.items():
                    hist_ret.setdefault(bk, []).append(val)
                day_bucket_vals = {}
                cur_d = d
                op0 = np.nan
                cpv = 0.0
                cv = 0.0
                triggered_today = False
                valid_session = False

            if sm < 0 or sm > eod_m:
                continue

            if np.isnan(op0):
                # Require session to start at/near 09:30 NY open
                if sm <= 5:
                    op0 = o[i]
                    valid_session = True
                else:
                    continue
            if not valid_session:
                continue

            typ = (h[i] + l[i] + c[i]) / 3.0
            cpv += typ * v[i]
            cv += v[i]
            vwap[i] = cpv / cv

            bk = min(25, max(0, sm // 15))
            hl = hist_ret.get(bk)
            if hl and len(hl) >= min_hist and np.isfinite(prev_c[i]) and np.isfinite(d_atr[i]) and d_atr[i] > 0:
                sig = float(np.mean(hl[-lb_days:]))
                sig_arr[i] = sig
                if sig > 0:
                    ref_u = max(op0, prev_c[i])
                    ref_l = min(op0, prev_c[i])
                    ub[i] = ref_u * (1.0 + k_mult * sig)
                    lb[i] = ref_l * (1.0 - k_mult * sig)
                    if not triggered_today and start_m <= sm <= end_m:
                        if c[i] > ub[i]:
                            first_break[i] = 1
                            triggered_today = True
                        elif c[i] < lb[i]:
                            first_break[i] = -1
                            triggered_today = True

            if op0 > 0 and (sm % 15 == 10):
                day_bucket_vals[bk] = abs(c[i] / op0 - 1.0)

        return {
            "idx": idx,
            "ub": pd.Series(ub, index=df.index),
            "lb": pd.Series(lb, index=df.index),
            "vwap": pd.Series(vwap, index=df.index),
            "d_atr": pd.Series(d_atr, index=df.index),
            "sig": pd.Series(sig_arr, index=df.index),
            "first_break": pd.Series(first_break, index=df.index),
            "smin": pd.Series(smin, index=df.index),
        }

    # (2) ENTRY RULE — first closed M5 bar in 09:45-12:00 NY breaking noise band
    def detect_on_bar(self, state: Dict[str, Any], i: int) -> Optional[Dict[str, Any]]:
        fb = int(state["first_break"].iloc[i])
        if fb == 1:
            return {"direction": "BUY", "i": i}
        if fb == -1:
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
        flat_utc = _eod_flat_utc_iso(bar_ts, str(params["eod_flat_ny"]))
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
            rr_primary=0.0,
            score=78,
            score_components={"us100_aplus_morning_k17": 78.0},
            checks=checks,
            analysis=analysis,
            params=dict(params),
            params_version=self.version,
            extra={
                "order_type": "MARKET",
                "time_managed": True,
                "required_exit": "EOD_1555_NY",
                "flat_time_utc": flat_utc,
                "trade_mgmt": {
                    "be_trigger_r": float(params["be_trigger_r"]),
                    "be_lock_r": float(params["be_lock_r"]),
                    "eod_flat_ny": str(params["eod_flat_ny"]),
                    "eod_flat_tz": "America/New_York",
                    "flat_time_utc": flat_utc,
                    "max_trades_per_day": 1,
                },
            },
            metadata={
                "source": "lilfish_r24_aplus_morning_k17",
                "order_type": "MARKET",
                "time_managed": True,
                "required_exit": "EOD_1555_NY",
                "flat_time_utc": flat_utc,
            },
        )

    # (4) STOP RULE — Session VWAP -/+ 0.10 * D1 ATR(14)
    def calculate_risk(
        self, df: pd.DataFrame, state: Dict[str, Any], i: int, direction: str, params: Dict[str, Any]
    ) -> Dict[str, float]:
        entry = float(df["close"].iloc[i])
        vw = float(state["vwap"].iloc[i])
        da = float(state["d_atr"].iloc[i])
        buf = float(params["vwap_buf_atr"]) * da
        if not (np.isfinite(vw) and np.isfinite(da) and da > 0):
            return {"entry": entry, "sl": entry, "risk": 0.0}
        sl = (vw - buf) if direction == "BUY" else (vw + buf)
        risk = (entry - sl) if direction == "BUY" else (sl - entry)
        if risk <= 0:
            return {"entry": entry, "sl": sl, "risk": 0.0}
        return {"entry": entry, "sl": sl, "risk": risk}

    # (5) TARGET LADDER — empty (EOD runner with BE-Lock)
    def calculate_targets(
        self, entry: float, risk: float, direction: str, params: Dict[str, Any]
    ) -> List[float]:
        return []

    # (6) REASONING — observable conditions only
    def explain_signal(
        self, state: Dict[str, Any], i: int, direction: str, params: Dict[str, Any], extra: Dict[str, Any]
    ):
        ub = float(state["ub"].iloc[i])
        lb = float(state["lb"].iloc[i])
        vw = float(state["vwap"].iloc[i])
        da = float(state["d_atr"].iloc[i])
        sm = int(state["smin"].iloc[i])
        checks = [
            {
                "label": "Morning NY noise-band break",
                "ok": True,
                "detail": f"dir={direction} smin={sm} ub={ub:.2f} lb={lb:.2f}",
            },
            {
                "label": "VWAP + D1 ATR stop anchor",
                "ok": bool(np.isfinite(vw) and np.isfinite(da) and da > 0),
                "detail": f"vwap={vw:.2f} d_atr14={da:.2f} buf={params['vwap_buf_atr']}x",
            },
        ]
        analysis = (
            f"US100 M5 A+ Morning {direction} (k={params['k_mult']}): closed outside 14-day noise band "
            f"(smin={sm}m from NY open). Stop at VWAP -/+ {params['vwap_buf_atr']}x D1 ATR(14). "
            f"BE-Lock +{params['be_trigger_r']}R -> +{params['be_lock_r']}R; flat {params['eod_flat_ny']} NY."
        )
        return checks, analysis

    # (7) BACKTEST SUPPORT
    def tp_rrs(self, params: Dict[str, Any]) -> List[float]:
        return []
