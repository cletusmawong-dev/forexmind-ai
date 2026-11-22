"""
FOREXMIND FINAL PACKAGE 2026-11-17  |  READY TO IMPLEMENT  |  rules frozen, verified
ID: strategy_usdjpy_london_trend_cont   SHORT: UJLTC (UJ-LTC)   VERSION: 1.0
PAIR: USDJPY only (never on other pairs)
FEED: CLOSED 15M bars (D1 for ATR only)   (all times UTC, bar OPEN times; see guide for broker/server time)
STATUS: PAUSED at start - probationary and sparse (~5 trades a year), risk_weight 0.5, plan UJ_LTC_LOCKED
PARAMETERS (frozen, do not tune):
  Move    : London move = (close of 11:45 UTC bar - open of 07:00 UTC bar) / D1 ATR14
  Signal  : the 15M bar opening 13:15 UTC, Mon-Fri. BUY if move >= +0.8 ATR, SELL if <= -0.8 ATR. No other filter
  Entry   : fill at the 13:30 UTC open; max one trade per day
  SL      : signal close -/+ 0.6 x D1 ATR14   |   TP: none (20R placeholder, ignored)
  BE      : none   |   Trail: after +1.5R trail 1.0R behind best price
  Time exit: flatten at the 20:45 UTC 5m close the same day
  Filters : no NFP skip; spread guard 0.030 (research 0.015); 1 open position
  Risk    : 0.5 x book risk
VERIFIED: run_r15_local_tests.py -> 57/57 trades matched, PF 2.80 spread-only (2.6 all costs), +20.4R, WR 63.2%, 0 lookahead mismatches
GUIDE: FOREXMIND_IMPLEMENTATION_GUIDE_FINAL.md (entry/SL/TP/BE/trail/time exit, risk, kill criteria)
------------------------------------------------------------------------------
FOREXMIND strategy module: USDJPY London-Trend Continuation (NY continuation after a LARGE one-way London session)
(research name: UJ_LTC, round-15 second USDJPY idea)
Follows strategies/ STRATEGY MODULE TEMPLATE (owner spec 2026-11-02).
=============================================================================

MARKET / TIMEFRAME: USDJPY ONLY, 15M entries. 1D used for the ATR yardstick only.

DO NOT enable on EURUSD / GBPUSD / NZDUSD / XAUUSD. The same rule was tested on them in
round 15: EURUSD walk-forward PF 0.52 (no edge); GBPUSD walk-forward PF 1.34 but only +0.07R per
trade, PF 1.21 at 1.5x costs and t-stat ~1.8 (failed the bar, not shipped).
STATUS: PROBATIONARY, SPARSE. ~5 trades a year (57 in 10.8 years), t-stat 2.4.
It passed the round-15 bar (walk-forward OOS PF 2.12, 7 of 8 OOS years positive, one-step
neighbour settings PF 1.18-3.2 on 2019-26 (threshold 0.6 is the weak one), 1.5x costs WF PF 1.96) but
5 trades a year can't be validated quickly and one year (2026) is about 28% of the total profit. Trade it at HALF book risk
(risk_weight=0.5), start paused, and do not count on it for the prop pass.

RULES (UTC; closed 15M bars only; bar times = bar OPEN times) — EXACT passing settings
  1. London session = 15M bars opening 07:00 ... 11:45 UTC (07:00 <= open < 12:00).
  2. London open price  = OPEN of the 07:00 bar of that UTC calendar day.
     London close price = CLOSE of the 11:45 bar of that day (both bars must exist, else no trade).
  3. London move = (London close - London open) / D1 ATR14 (D1 = 22:00 UTC session,
     last COMPLETED D1 bar, Wilder-free rolling-mean ATR14 exactly as research `atr`).
  4. Signal bar = the 15M bar that OPENS at 13:15 UTC (closes 13:30), Monday-Friday by
     the bar's UTC calendar weekday (research dayofweek < 5).
  5. BUY if London move >= +0.8 ATR; SELL if London move <= -0.8 ATR. No D1-trend filter, no
     London-range-position filter (both variants were tested and are WORSE on USDJPY).
  6. Entry (research): next 15M bar open = 13:30 UTC. Candidate.entry = signal-bar close.
  7. SL = signal close -/+ 0.6 x D1 ATR14. No fixed TP (20R placeholder; locked plan ignores it).
  8. Management (engine plan UJ_LTC_LOCKED, NOT the strategy itself):
       - NO break-even
       - once unrealised reaches +1.5R, trail the stop 1.0R behind the best price (only tightens)
       - flatten at the 20:45 UTC 5m bar close (same day, research minutes_until(…, 20, 45))
       - one open position per symbol; skip entry if live spread > 0.030 (research 0.015)
  9. At most one signal per day by construction (13:15 bar only). No NFP skip.

Research cost model (round 15): quoted spread 0.015 + slippage 0.004 + commission 0.007 per
round turn + swap 0.004/night (none here: intraday). Net of all that: PF 2.6 (full 2016-26),
walk-forward OOS PF 2.12.

TEMPLATE CONTRACT NOTES: D1 is resampled from 15M inside compute() at the 22:00 UTC session
with completed-bar alignment (stub filter min_d1_bar_count=32 for USDJPY, equals research
m5 count>100). detect_on_bar only reads state. higher_frames is unused.

NOT FINANCIAL ADVICE. Past backtest results do not guarantee future results.
"""
from __future__ import annotations
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

from .base import BaseStrategy, Candidate

ALLOWED_MARKETS = ("USDJPY",)
FORBIDDEN_MARKETS = ("EURUSD", "GBPUSD", "NZDUSD", "XAUUSD")


# ----------------------------------------------------------------------------- helpers
def _atr(df: pd.DataFrame, n: int = 14) -> pd.Series:
    pc = df["close"].shift(1)
    tr = pd.concat(
        [df["high"] - df["low"], (df["high"] - pc).abs(), (df["low"] - pc).abs()],
        axis=1,
    ).max(axis=1)
    return tr.rolling(n, min_periods=n).mean()


def _to_utc_frame(df: pd.DataFrame, offset_hours: float = 0.0) -> pd.DataFrame:
    """Return an OHLC frame with a tz-aware UTC DatetimeIndex (bar OPEN time)."""
    out = df
    if not isinstance(out.index, pd.DatetimeIndex):
        for col in ("time", "datetime", "timestamp", "date"):
            if col in out.columns:
                vals = out[col]
                if np.issubdtype(vals.dtype, np.number):
                    idx = pd.to_datetime(vals, unit="ms" if vals.iloc[0] > 1e11 else "s", utc=True)
                else:
                    idx = pd.to_datetime(vals, utc=offset_hours == 0)
                out = out.set_index(pd.DatetimeIndex(idx))
                break
    idx = out.index
    if idx.tz is None:
        idx = idx - pd.Timedelta(hours=offset_hours)
        idx = idx.tz_localize("UTC")
    else:
        idx = idx.tz_convert("UTC")
    out = out.copy()
    out.index = idx
    out.columns = [c.lower() for c in out.columns]
    return out[["open", "high", "low", "close"]].astype(float)


def _resample(df: pd.DataFrame, rule: str, offset=None) -> pd.DataFrame:
    kw = {"offset": offset} if offset is not None else {}
    r = df.resample(rule, label="left", closed="left", **kw)
    out = pd.concat([r["open"].first(), r["high"].max(), r["low"].min(), r["close"].last()], axis=1)
    out.columns = ["open", "high", "low", "close"]
    return out.dropna()


def _align_completed(htf_values: pd.DataFrame, period: pd.Timedelta, ltf_index: pd.DatetimeIndex) -> pd.DataFrame:
    """For each LTF bar OPEN time t, take the last HTF row whose close (open+period) <= t."""
    v = htf_values.copy()
    v["_avail"] = v.index + period
    v = v.sort_values("_avail")
    left = pd.DataFrame({"_t": ltf_index})
    merged = pd.merge_asof(left, v, left_on="_t", right_on="_avail", direction="backward")
    merged.index = ltf_index
    return merged.drop(columns=["_t", "_avail"])


def minutes_to_close(ts, hour: int = 20, minute: int = 45) -> np.ndarray:
    """Matches research strats9.minutes_until(ts, 20, 45): minutes from the entry time to the next 20:45 UTC."""
    t = pd.DatetimeIndex(ts)
    tgt = t.normalize() + pd.Timedelta(hours=hour, minutes=minute)
    tgt = tgt.where(tgt > t, tgt + pd.Timedelta("1D"))
    return ((tgt - t).total_seconds() // 60).astype(int).values


def spread_guard_for(market: str, params: Dict[str, Any]) -> Tuple[float, float]:
    guards = params.get("max_spread_by_market") or {}
    research = params.get("research_spread_by_market") or {}
    return float(guards.get(market, 0.030)), float(research.get(market, 0.0))


# ----------------------------------------------------------------------------- strategy
class USDJPYLondonTrendContStrategy(BaseStrategy):
    id = "strategy_usdjpy_london_trend_cont"
    name = "USDJPY London-Trend Continuation"
    short_name = "UJLTC"
    description = (
        "USDJPY only: at the 13:15 UTC 15M close, if London (07:00-12:00 UTC) moved >= 0.8 x D1 ATR "
        "from its 07:00 open to its 11:45 close, continue in that direction at the 13:30 open. Stop 0.6 x D1 ATR; "
        "no BE; trail 1R behind after +1.5R; flatten at the 20:45 UTC bar close. ~5 trades a year. "
        "PROBATIONARY — half book risk, start paused."
    )
    version = "1.0"
    markets = list(ALLOWED_MARKETS)
    timeframes = ["15M"]
    min_bars = 300

    base_params: Dict[str, Any] = {
        "server_utc_offset_hours": 0.0,
        "london_start_hour_utc": 7,
        "london_end_hour_utc": 12,           # bars with open hour in [7, 12)
        "signal_hour_utc": 13,
        "signal_minute_utc": 15,
        "max_weekday": 4,                    # Mon-Fri (research dayofweek < 5)
        "d1_session_offset_hours": 22,
        "atr_period": 14,
        "london_move_atr": 0.8,
        "stop_atr": 0.6,
        "min_risk_atr": 0.02,                # research spec filter; 0.6-ATR stop always clears it
        "rr_placeholder": 20.0,
        "be_trigger_r": 0.0,
        "be_lock_r": 0.0,
        "trail_start_r": 1.5,
        "trail_dist_r": 1.0,
        "hold_business_days": 0,
        "session_close_hour_utc": 20,
        "session_close_minute_utc": 45,
        "max_open_positions": 1,
        "signal_bar_minutes": 15,
        "min_d1_bar_count_usdjpy": 32,
        "max_spread_by_market": {"USDJPY": 0.030},
        "research_spread_by_market": {"USDJPY": 0.015},
        "skip_nfp": False,
        "probationary": True,
        "risk_weight": 0.5,
        "management_plan": "UJ_LTC_LOCKED",
        "start_paused": True,
    }
    experiment_variables: Dict[str, Any] = {
        "london_move_atr": {"type": "float", "min": 0.6, "max": 1.0},
        "stop_atr": {"type": "float", "min": 0.6, "max": 0.9},
        "trail_start_r": {"type": "float", "min": 1.0, "max": 2.0},
    }

    def compute(self, df: pd.DataFrame, params: Dict[str, Any]) -> Dict[str, Any]:
        p = {**self.base_params, **(params or {})}
        base = _to_utc_frame(df, float(p["server_utc_offset_hours"]))
        out = base.copy()

        off_h = int(p["d1_session_offset_hours"])
        d1 = _resample(base, "1D", offset=f"{off_h}h")
        if len(d1):
            bar_count = base["close"].resample("1D", offset=f"{off_h}h", label="left", closed="left").count().reindex(d1.index)
            d1 = d1[bar_count.fillna(0) > int(p["min_d1_bar_count_usdjpy"])]
        datr = _atr(d1, int(p["atr_period"]))
        hv = pd.DataFrame({"datr": datr.values}, index=d1.index)
        al = _align_completed(hv, pd.Timedelta(days=1), out.index)
        out["datr"] = al["datr"].values

        ix = out.index
        day = ix.floor("1D")
        h0 = int(p["london_start_hour_utc"]); h1 = int(p["london_end_hour_utc"])
        is_lon_open = (ix.hour == h0) & (ix.minute == 0)
        is_lon_last = (ix.hour == h1 - 1) & (ix.minute == 45)
        lon_open = pd.Series(np.where(is_lon_open, out["open"].values, np.nan), index=ix).groupby(day).transform("max")
        lon_close = pd.Series(np.where(is_lon_last, out["close"].values, np.nan), index=ix).groupby(day).transform("max")
        out["london_open"] = lon_open.values
        out["london_close"] = lon_close.values
        out["london_move"] = ((lon_close - lon_open) / out["datr"]).values

        is_signal_bar = (ix.hour == int(p["signal_hour_utc"])) & (ix.minute == int(p["signal_minute_utc"])) & (ix.dayofweek <= int(p["max_weekday"]))
        out["is_signal_bar"] = is_signal_bar

        n = len(out)
        sig = np.zeros(n, dtype=int)
        stop = np.full(n, np.nan)
        close = out["close"].values
        mv = out["london_move"].values
        datr_v = out["datr"].values
        thr = float(p["london_move_atr"]); stop_m = float(p["stop_atr"]); min_r = float(p["min_risk_atr"])
        for i in range(n):
            if not is_signal_bar[i]:
                continue
            if not np.isfinite(mv[i]) or not np.isfinite(datr_v[i]) or datr_v[i] <= 0:
                continue
            c = close[i]; a = datr_v[i]
            if mv[i] >= thr:
                st = c - stop_m * a
                if (c - st) > min_r * a:
                    sig[i], stop[i] = 1, st
            elif mv[i] <= -thr:
                st = c + stop_m * a
                if (st - c) > min_r * a:
                    sig[i], stop[i] = -1, st
        out["signal"] = sig
        out["signal_stop"] = stop
        risk_abs = (out["close"] - out["signal_stop"]).abs()
        out["signal_target"] = out["close"] + np.sign(sig) * float(p["rr_placeholder"]) * risk_abs

        state: Dict[str, Any] = {c: out[c] for c in out.columns}
        state["time_utc"] = pd.Series(out.index, index=out.index)
        state["frame"] = out
        return state

    def detect_on_bar(self, state: Dict[str, Any], i: int) -> Optional[Dict[str, Any]]:
        s = int(state["signal"].iloc[i])
        if s > 0:
            return {"direction": "BUY", "i": i}
        if s < 0:
            return {"direction": "SELL", "i": i}
        return None

    def build_candidate(self, state, i, event, df, market, timeframe, params, higher_frames, score_context) -> Optional[Candidate]:
        p = {**self.base_params, **(params or {})}
        mkt = str(market or "").upper()
        if mkt in FORBIDDEN_MARKETS or (mkt and mkt not in ALLOWED_MARKETS):
            return None
        direction = event["direction"]
        rk = self.calculate_risk(df, state, i, direction, p)
        if not np.isfinite(rk["risk"]) or rk["risk"] <= 0:
            return None
        tps = self.calculate_targets(rk["entry"], rk["risk"], direction, p)
        checks, analysis = self.explain_signal(state, i, direction, p, {})
        close_h = int(p["session_close_hour_utc"]); close_m = int(p["session_close_minute_utc"])
        sig_t = pd.DatetimeIndex([state["time_utc"].iloc[i]]) + pd.Timedelta(minutes=int(p.get("signal_bar_minutes", 15)))
        max_min = int(minutes_to_close(sig_t, close_h, close_m)[0])
        deadline = sig_t[0] + pd.Timedelta(minutes=max_min)
        max_sp, res_sp = spread_guard_for(mkt, p)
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
            rr_primary=(abs(tps[0] - rk["entry"]) / rk["risk"]) if tps else 0.0,
            score=50,
            score_components={"usdjpy_london_trend_cont_rules": 50.0},
            checks=checks,
            analysis=analysis,
            params={},
            params_version=self.version,
            extra={
                "management_plan": str(p.get("management_plan", "UJ_LTC_LOCKED")),
                "be_trigger_r": 0.0,
                "be_lock_r": 0.0,
                "trail_start_r": float(p["trail_start_r"]),
                "trail_dist_r": float(p["trail_dist_r"]),
                "hold_business_days": int(p["hold_business_days"]),
                "session_close_utc": f"{close_h:02d}:{close_m:02d}",
                "session_close_hour_utc": close_h,
                "session_close_minute_utc": close_m,
                "max_hold_minutes": max_min,
                "exit_deadline_utc": str(deadline),
                "no_fixed_tp": True,
                "rr_placeholder": float(p["rr_placeholder"]),
                "max_open_positions": int(p["max_open_positions"]),
                "max_spread": max_sp,
                "research_spread": res_sp,
                "london_open": float(state["london_open"].iloc[i]),
                "london_close": float(state["london_close"].iloc[i]),
                "london_move": float(state["london_move"].iloc[i]),
                "datr": float(state["datr"].iloc[i]),
                "candle_time_utc": str(state["time_utc"].iloc[i]),
                "probationary": bool(p.get("probationary", True)),
                "risk_weight": float(p.get("risk_weight", 0.5)),
                "start_paused": bool(p.get("start_paused", True)),
                "skip_nfp": bool(p.get("skip_nfp", False)),
                "backtest_fill": "next_bar_open",
                "overnight": False,
            },
            metadata={
                "source": (
                    "owner spec 2026-11-02 template; research round15 UJ_LTC exact: "
                    "london 07:00-12:00 move>=0.8 D1ATR, signal 13:15 bar, stop 0.6 D1ATR, trail 1.5/1.0, "
                    "flatten 20:45, USDJPY only, probationary half-size"
                )
            },
        )

    def calculate_risk(self, df, state, i, direction, params) -> Dict[str, float]:
        entry = float(df["close"].iloc[i])
        sl = float(state["signal_stop"].iloc[i])
        if not np.isfinite(sl):
            return {"entry": entry, "sl": entry, "risk": 0.0}
        return {"entry": entry, "sl": sl, "risk": abs(entry - sl)}

    def calculate_targets(self, entry: float, risk: float, direction: str, params: Dict[str, Any]) -> List[float]:
        p = {**self.base_params, **(params or {})}
        sign = 1.0 if direction == "BUY" else -1.0
        return [entry + sign * risk * float(p["rr_placeholder"])]

    def explain_signal(self, state, i, direction, params, extra):
        p = {**self.base_params, **(params or {})}
        buy = direction == "BUY"
        g = lambda k: state[k].iloc[i]
        thr = float(p["london_move_atr"])
        checks = [
            {"label": f"Signal bar {p['signal_hour_utc']:02d}:{p['signal_minute_utc']:02d} UTC, Mon-Fri",
             "ok": bool(g("is_signal_bar")), "detail": f"bar {g('time_utc')}"},
            {"label": f"London move (07:00 open -> 11:45 close) {'>=' if buy else '<='} {'+' if buy else '-'}{thr}x D1 ATR",
             "ok": bool(g("london_move") >= thr) if buy else bool(g("london_move") <= -thr),
             "detail": f"move={g('london_move'):.3f} open={g('london_open'):.3f} close={g('london_close'):.3f}"},
            {"label": f"Stop = {p['stop_atr']}x D1 ATR from the signal close", "ok": True,
             "detail": f"sl={g('signal_stop'):.3f} datr={g('datr'):.3f}"},
            {"label": f"No BE; trail {p['trail_dist_r']}R after +{p['trail_start_r']}R; flatten 20:45 UTC", "ok": True,
             "detail": "engine plan UJ_LTC_LOCKED; probationary half-size"},
        ]
        analysis = (
            f"{direction} USDJPY London-trend continuation: London moved {g('london_move'):.2f}x D1 ATR "
            f"({'up' if buy else 'down'}) by 11:45 UTC; continue at the 13:30 open. Stop {p['stop_atr']}x D1 ATR, "
            f"trail {p['trail_dist_r']}R after +{p['trail_start_r']}R, flatten 20:45 UTC. USDJPY only. Probationary."
        )
        return checks, analysis

    def tp_rrs(self, params) -> List[float]:
        return [float({**self.base_params, **(params or {})}["rr_placeholder"])]
