"""
R15 — M15 intraday noise-boundary breakout (Zarattini, Barbon & Aziz 2024 adaptation), US100.
Locked model C1 component for US100. Source: round15_intraday_ltf/run_oos_2026.py + LOCKED_RULES_ROUND15.md.

Rules
-----
* Session: US regular trading hours 09:30-16:00 America/New_York, Mon-Fri (DST handled via zoneinfo).
* sigma_t = mean over the previous 14 completed RTH sessions of |Close_(d,t) / Open_(d,09:30) - 1|, per minute t.
* Upper_t = max(Open_0930, Prev_RTH_Close)*(1+sigma_t); Lower_t = min(Open_0930, Prev_RTH_Close)*(1-sigma_t).
* CHECKPOINT TIMING (important): the locked backtest evaluates the boundary on the M1 close ONE MINUTE
  AFTER each quarter hour: M15-equivalent closes at 10:00, 10:15, ... 15:00 ET are read at 10:01, 10:16,
  ... 15:01 ET, and entry is the next M1 open (10:01 / 10:16 ... in the trade list = open of that minute).
  Standard 15M bars (closing at :00/:15/:30/:45) reproduce almost none of the locked trades, so this
  module is designed to be fed COMPLETED **M1** bars (timeframes = ["1M"]) and rebuilds the session
  minute grid exactly like the backtest. If fed 15M bars it falls back to standard 15M closes and the
  signals will NOT match the locked backtest (see IMPLEMENTATION_GUIDE.md).
* Long if checkpoint close > Upper; short if close < Lower.
* Trend filter: long only if Prev_RTH_Close > SMA20 of prior RTH closes; short only if below.
* Stop: Mid_t = midpoint of Upper_t and Lower_t.
* Volatility guard: 0.15*ATR14 <= |entry - SL| <= 1.50*ATR14, ATR14 = mean RTH range of prior 14 sessions.
  (Backtest uses the next-open entry; the module uses the checkpoint close as the entry estimate.)
* Max 1 trade per market per day (first valid checkpoint wins).
* NO take profit: exit on SL or forced flat at 15:55 ET. tps=[] -> TRADE MANAGER MUST close at 15:55 ET.

Data assumptions: df index = bar OPEN time in UTC.
"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from .base import BaseStrategy, Candidate

NY = ZoneInfo("America/New_York")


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
    if idx.tz is None:
        idx = idx.tz_localize("UTC")
    else:
        idx = idx.tz_convert("UTC")
    return pd.DatetimeIndex(idx).as_unit("ns")


class NoiseBoundaryUS100(BaseStrategy):
    id = "strategy_r15_noise_us100"
    name = "R15 US100 M15 Noise-Boundary Breakout (flat 15:55 ET)"
    short_name = "R15-NB-US100"
    description = (
        "US100: intraday momentum. After 10:00 ET, when price closes beyond the 14-day noise boundary "
        "(anchored to the 09:30 ET open and previous RTH close), and the previous RTH close is on the same side of its 20-day SMA, "
        "enter in the breakout direction. Stop at the middle of the noise area. No take profit: "
        "hold until the stop or the FORCED FLAT EXIT AT 15:55 America/New_York. Max 1 trade per day. "
        "Feed M1 bars: checkpoints are the M1 closes at 10:00, 10:15 ... 15:00 ET + 1 minute (10:01 ... 15:01 ET), "
        "as in the locked backtest. tps=[] because the exit is time-managed."
    )
    version = "1.0"
    markets = ["US100"]
    timeframes = ["1M"]
    min_bars = 12000   # ~21 RTH sessions of M1 bars (needs 20 prior sessions for SMA20)

    SL_MODE = "mid_band"
    TREND = "sma20"

    base_params: Dict[str, Any] = {
        "lookback_days": 14,
        "sma_days": 20,
        "atr_days": 14,
        "first_check_min": 30,     # 10:00 ET (minutes after 09:30)
        "last_check_min": 330,     # 15:00 ET
        "check_step_min": 15,
        "checkpoint_offset_min": 0,  # 0 = locked backtest (M1 close 1 min after quarter hour); only for M1 input
        "min_risk_atr": 0.15,
        "max_risk_atr": 1.50,
        "flat_minute_et": 385,     # 15:55 ET
    }
    experiment_variables: Dict[str, Any] = {
        "lookback_days": {"type": "int", "min": 7, "max": 30},
        "min_risk_atr": {"type": "float", "min": 0.05, "max": 0.5},
        "max_risk_atr": {"type": "float", "min": 1.0, "max": 3.0},
    }

    def compute(self, df: pd.DataFrame, params: Dict[str, Any]) -> Dict[str, Any]:
        idx = _utc_index(df)
        n = len(df)
        o = df["open"].to_numpy(float); h = df["high"].to_numpy(float)
        l = df["low"].to_numpy(float); c = df["close"].to_numpy(float)
        step = 1
        if n > 2:
            dmin = np.median(np.diff(idx.asi8) / 60e9)
            step = int(round(dmin))
        is_m1 = step <= 1

        et = idx.tz_convert(NY)
        mins = (et.hour * 60 + et.minute).to_numpy()
        dow = et.day_of_week.to_numpy()
        dates = et.date
        in_rth = (mins >= 570) & (mins < 960) & (dow < 5)

        # Build session-day minute grids (forward-filled), identical to build_session_days()
        pos = np.flatnonzero(in_rth)
        days: List[Dict[str, Any]] = []
        if len(pos):
            order = pd.DataFrame({"p": pos, "d": dates[pos], "m": mins[pos] - 570})
            for dd, g in order.groupby("d", sort=True):
                if is_m1:
                    current_partial = (dates[-1] == dd and mins[-1] < 960)
                    if len(g) < 195 and not current_partial:
                        continue
                else:
                    current_partial = (dates[-1] == dd and mins[-1] < 960)
                    if len(g) < 13 and not current_partial:
                        continue
                L = 390
                gm = g["m"].to_numpy()
                gp = g["p"].to_numpy()
                O = np.full(L, np.nan); H = np.full(L, np.nan); Lo = np.full(L, np.nan); C = np.full(L, np.nan)
                P = np.full(L, -1)
                O[gm] = o[gp]; H[gm] = h[gp]; Lo[gm] = l[gp]; C[gm] = c[gp]; P[gm] = gp
                if np.isnan(C[0]):
                    continue
                for m in range(1, L):
                    if np.isnan(C[m]):
                        O[m] = H[m] = Lo[m] = C[m] = C[m - 1]
                days.append({"date": dd, "o": O, "h": H, "l": Lo, "c": C, "pos": P})

        sig_dir = np.zeros(n, dtype=int)
        sig_sl = np.full(n, np.nan)
        info: Dict[int, Dict[str, Any]] = {}
        if days:
            C_all = np.array([d["c"] for d in days])
            O_all = np.array([d["o"] for d in days])
            H_all = np.array([d["h"] for d in days])
            L_all = np.array([d["l"] for d in days])
            closes = C_all[:, -1]
            ranges = H_all.max(axis=1) - L_all.min(axis=1)
            abs_ret = np.abs(C_all / O_all[:, [0]] - 1.0)
            lb = int(params["lookback_days"]); sd = int(params["sma_days"]); ad = int(params["atr_days"])
            off = int(params["checkpoint_offset_min"]) if is_m1 else -14
            checks = list(range(int(params["first_check_min"]), min(int(params["last_check_min"]) + 1, 390 - 15),
                                int(params["check_step_min"])))
            for i in range(max(lb + 1, sd), len(days)):
                d = days[i]
                atr = ranges[max(0, i - ad):i].mean() if i >= ad else np.nan
                if np.isnan(atr) or atr <= 0:
                    continue
                sigma = abs_ret[i - lb:i].mean(axis=0)
                o_d = d["o"][0]; prev_c = closes[i - 1]
                sma = closes[max(0, i - sd):i].mean()
                upper = max(o_d, prev_c) * (1.0 + sigma)
                lower = min(o_d, prev_c) * (1.0 - sigma)
                allow_l = (self.TREND != "sma20") or (prev_c > sma)
                allow_s = (self.TREND != "sma20") or (prev_c < sma)
                for m in checks:
                    mm = m + off
                    if mm < 0:
                        continue
                    px = d["c"][mm]
                    direction = 1 if (allow_l and px > upper[mm]) else (-1 if (allow_s and px < lower[mm]) else 0)
                    if direction == 0:
                        continue
                    if self.SL_MODE == "opp_band":
                        sl = lower[mm] if direction == 1 else upper[mm]
                    else:
                        sl = 0.5 * (upper[mm] + lower[mm])
                    risk = direction * (px - sl)
                    if risk < float(params["min_risk_atr"]) * atr or risk > float(params["max_risk_atr"]) * atr:
                        continue
                    p = int(d["pos"][mm])
                    if p < 0:
                        q = d["pos"][:mm + 1]
                        q = q[q >= 0]
                        if len(q) == 0:
                            break
                        p = int(q[-1])
                    sig_dir[p] = direction
                    sig_sl[p] = sl
                    info[p] = {"upper": float(upper[mm]), "lower": float(lower[mm]), "atr": float(atr),
                               "prev_c": float(prev_c), "sma20": float(sma), "date": str(d["date"]),
                               "checkpoint_et_min": int(570 + mm)}
                    break
        return {"sig_dir": sig_dir, "sig_sl": sig_sl, "info": info, "close": c, "index": idx, "is_m1": is_m1}

    def detect_on_bar(self, state: Dict[str, Any], i: int) -> Optional[Dict[str, Any]]:
        d = int(state["sig_dir"][i])
        if d == 0:
            return None
        return {"direction": "BUY" if d == 1 else "SELL", "i": i}

    def calculate_risk(self, df, state, i, direction, params) -> Dict[str, float]:
        entry = float(state["close"][i])
        sl = float(state["sig_sl"][i])
        d = 1 if direction == "BUY" else -1
        risk = d * (entry - sl)
        return {"entry": entry, "sl": sl, "risk": risk}

    def calculate_targets(self, entry: float, risk: float, direction: str,
                          params: Dict[str, Any]) -> List[float]:
        return []   # no TP: time-managed exit (flat 15:55 ET) by the trade manager

    def build_candidate(self, state, i, event, df, market, timeframe, params,
                        higher_frames, score_context) -> Optional[Candidate]:
        direction = event["direction"]
        rk = self.calculate_risk(df, state, i, direction, params)
        if rk["risk"] <= 0:
            return None
        tps = self.calculate_targets(rk["entry"], rk["risk"], direction, params)
        checks, analysis = self.explain_signal(state, i, direction, params, {})
        inf = state["info"].get(i, {})
        flat_utc = None
        if inf:
            d0 = pd.Timestamp(inf["date"]).tz_localize(NY) + pd.Timedelta(minutes=570 + int(params["flat_minute_et"]))
            flat_utc = str(d0.tz_convert("UTC"))
        return Candidate(
            strategy_id=self.id,
            market=market,
            timeframe=timeframe,
            direction=direction,
            candle_time=str(df.index[i]),
            entry=rk["entry"],
            entry_zone=[rk["entry"], rk["entry"]],
            sl=rk["sl"],
            tps=tps,
            risk=rk["risk"],
            rr_primary=0.0,
            score=60,
            score_components={"noise_breakout": 60.0},
            checks=checks,
            analysis=analysis,
            params={},
            params_version=self.version,
            extra={},
            metadata={
                "source": "Round 15 locked model C1 (US100)",
                "order_type": "MARKET",
                "entry_note": "backtest enters at the next M1 open; entry here is the checkpoint close (estimate)",
                "trail_managed": False,
                "time_managed": True,
                "required_exit": "TRADE MANAGER MUST close the position at 15:55 America/New_York (flat before US close)",
                "flat_time_utc": flat_utc,
                "flat_time_et": "15:55",
                "max_trades_per_day": 1,
                "session_date_et": inf.get("date"),
                "input_is_m1": bool(state["is_m1"]),
                "risk_usd_default": 30,
            },
        )

    def explain_signal(self, state, i, direction, params, extra):
        inf = state["info"].get(i, {})
        d = 1 if direction == "BUY" else -1
        px = float(state["close"][i]); sl = float(state["sig_sl"][i])
        up = inf.get("upper", float("nan")); lo = inf.get("lower", float("nan"))
        cm = inf.get("checkpoint_et_min", 0)
        checks = [
            {"label": "Close beyond noise boundary", "ok": bool(px > up) if d == 1 else bool(px < lo),
             "detail": f"close={px:.2f} upper={up:.2f} lower={lo:.2f}"},
            {"label": "Checkpoint in 10:00-15:00 ET window", "ok": True,
             "detail": f"checkpoint {cm // 60:02d}:{cm % 60:02d} ET"},
        ]
        if self.TREND == "sma20":
            pc, sm = inf.get("prev_c", float("nan")), inf.get("sma20", float("nan"))
            checks.append({"label": "Prev RTH close vs SMA20 aligned", "ok": bool(pc > sm) if d == 1 else bool(pc < sm),
                           "detail": f"prev close={pc:.2f} SMA20={sm:.2f}"})
        analysis = (f"{direction} US100: price closed {'above the upper' if d == 1 else 'below the lower'} noise boundary. "
                    f"SL {sl:.2f} ({'mid band' if self.SL_MODE == 'mid_band' else 'opposite band'}). No TP; exit at SL or forced flat 15:55 ET.")
        return checks, analysis

    def tp_rrs(self, params) -> List[float]:
        return []
