"""
FOREXMIND FINAL PACKAGE 2026-11-17  |  READY TO IMPLEMENT  |  rules frozen, verified
ID: strategy_fx_eod_trend_fade   SHORT: FXFADE   VERSION: 1.0
PAIR: EURUSD, GBPUSD, USDJPY only (NOT NZDUSD, NOT gold)
FEED: CLOSED 15M bars   (all times UTC, bar OPEN times; see guide for broker/server time)
STATUS: PAUSED at start - probationary, risk_weight 0.5, plan FX_EOD_FADE_LOCKED. Unpause only after the broker swap is written down
PARAMETERS (frozen, do not tune):
  Trend   : last completed D1 close>SMA50>SMA200 = up, reverse = down, otherwise no trade
  Signal  : the 15M bar opening 19:15 UTC, Monday-Thursday only. Day move = (19:15 close - 00:00 UTC open) / D1 ATR14
  Entry   : D1 up and day move <= -1.1 ATR -> BUY; D1 down and day move >= +1.1 ATR -> SELL; fill at the 19:30 UTC open
  SL      : signal close -/+ 0.75 x D1 ATR14   |   TP: none (20R placeholder, ignored)
  BE      : none   |   Trail: none   |   Partials: none
  Time exit: 06:00 UTC next calendar morning (always one overnight; no Friday entries, no weekend holds)
  Filters : no NFP skip; spread guard EURUSD 0.00024 / GBPUSD 0.00030 / USDJPY 0.030; 1 open position per pair
  Risk    : 0.5 x book risk (Fast phase 1 = $100 before the gate)
VERIFIED: run_r13_local_tests.py -> 169/169 pooled trades matched (48 + 52 + 69), PF 1.86, +22.7R, WR 60.9%, 0 lookahead mismatches
GUIDE: FOREXMIND_IMPLEMENTATION_GUIDE_FINAL.md (entry/SL/TP/BE/trail/time exit, risk, kill criteria)
------------------------------------------------------------------------------
FOREXMIND strategy module: FX End-of-Day Trend-Pullback Fade
(research name: FX_EOD_TREND_PULLBACK_FADE / FX-EODF, round-13 6th leg)
Follows strategies/ STRATEGY MODULE TEMPLATE (owner spec 2026-11-02).
=============================================================================

MARKET / TIMEFRAME: EURUSD, GBPUSD, USDJPY only, 15M entries. 1D used for
trend + ATR only.

DO NOT enable this module on NZDUSD (same rules PF 0.52) or on XAUUSD / any
other pair. STATUS: PROBATIONARY. Small edge (avg +0.13R, 158/169 exits are
time exits, one +6.4R trade, ex-2026 PF 1.60, GBPUSD OOS 0.87, EURUSD IS 1.01).
Trade it at HALF the book risk (risk_weight=0.5) until it confirms live for
a few months. Then, and only then, consider full size.

RULES (UTC; closed 15M bars only; bar times = bar OPEN times) — EXACT passing
  1. D1 session is 22:00 UTC. Stub filter: min_d1_bar_count=36 on EURUSD/GBPUSD
     and 32 on USDJPY (15M proxies that reproduce research m5 count>100 exactly).
     compute() picks the threshold from the median close (>10 → USDJPY).
  2. D1 trend (no ADX): last completed D1 close>SMA50>SMA200 → up;
     close<SMA50<SMA200 → down; otherwise no trade. SMA200 min_periods=100.
  3. Signal bar: the 15M bar that OPENS at 19:15 UTC (it closes at 19:30).
     Monday–Thursday only, by the bar's UTC calendar weekday
     (research: ix.dayofweek < 4). No Friday signals, so no weekend holds.
  4. Day open = that calendar day's 00:00 UTC 15M open. Day move =
     (19:15-bar close − 00:00 open) ÷ D1 ATR14 (completed-bar align).
  5. If trend is UP and day move ≤ −1.1 ATR → BUY. If trend is DOWN and day
     move ≥ +1.1 ATR → SELL. Research fills at the next 15M open = 19:30 UTC.
  6. SL = signal close ∓ 0.75 × D1 ATR14. No fixed TP (20R placeholder; locked
     plan ignores it). Research also requires risk > 0.05 × D1 ATR (always true
     for a 0.75-ATR stop).
  7. Management (engine plan FX_EOD_FADE_LOCKED, NOT the strategy itself):
       - NO break-even, NO trailing, NO partials, NO AI
       - flatten at 06:00 UTC the next calendar morning (one rollover held)
       - skip entry if live spread > 2× research (EURUSD 0.00024, GBPUSD 0.00030,
         USDJPY 0.030)
       - one open position per symbol (the three pairs may signal the same night)

Overnight / swap: every trade is held overnight (~10.5h if it runs to the time
exit). Confirm the broker's EURUSD, GBPUSD and USDJPY swap before unpausing.
Research swap 0.05R/night → PF 1.49; 0.10R/night → PF 1.19. If live swap is
around 0.10R/night or worse, keep this module paused.

TEMPLATE CONTRACT NOTES: D1 is resampled from 15M inside compute() at the 22:00
UTC session with completed-bar alignment. detect_on_bar only reads state.
higher_frames is unused. Candidate.entry = close of the 19:15 signal bar.
Research filled at the 19:30 open + half spread, 5m execution, stop-first,
stop fill at the worse of stop/open on gaps. Sessions are UTC. No NFP skip.

NOT FINANCIAL ADVICE. Past backtest results do not guarantee future results.
"""
from __future__ import annotations
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

from .base import BaseStrategy, Candidate

ALLOWED_MARKETS = ("EURUSD", "GBPUSD", "USDJPY")
FORBIDDEN_MARKETS = ("NZDUSD",)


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
                    idx = pd.to_datetime(
                        vals, unit="ms" if vals.iloc[0] > 1e11 else "s", utc=True
                    )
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
    out = pd.concat(
        [r["open"].first(), r["high"].max(), r["low"].min(), r["close"].last()],
        axis=1,
    )
    out.columns = ["open", "high", "low", "close"]
    return out.dropna()


def _align_completed(
    htf_values: pd.DataFrame, period: pd.Timedelta, ltf_index: pd.DatetimeIndex
) -> pd.DataFrame:
    """For each LTF bar OPEN time t, take the last HTF row whose close (open+period) <= t."""
    v = htf_values.copy()
    v["_avail"] = v.index + period
    v = v.sort_values("_avail")
    left = pd.DataFrame({"_t": ltf_index})
    merged = pd.merge_asof(left, v, left_on="_t", right_on="_avail", direction="backward")
    merged.index = ltf_index
    return merged.drop(columns=["_t", "_avail"])


def exit_deadline_utc(ts, hold_bdays: int = 0, hour: int = 6, minute: int = 0) -> pd.DatetimeIndex:
    """Matches research lib10.hold_days(t, 0, 6, 0): 06:00 UTC next calendar morning
    when the 19:30 signal time is already past 06:00 the same day.
    """
    t = pd.DatetimeIndex(ts)
    base = t.normalize() + pd.Timedelta(hours=hour, minutes=minute)
    base = base.where(base > t, base + pd.Timedelta("1D"))
    out = []
    for b in base:
        x = b
        k = 0
        while k < hold_bdays and x.dayofweek < 4:
            x = x + pd.Timedelta("1D")
            k += 1
        out.append(x)
    return pd.DatetimeIndex(out)


def min_d1_bar_count_for(close: pd.Series, params: Dict[str, Any]) -> int:
    """USDJPY 15M count>32 and EUR/GBP 15M count>36 match research m5>100 exactly."""
    by = params.get("min_d1_bar_count_by_market") or {}
    med = float(pd.Series(close).median())
    if med > 10:
        return int(by.get("USDJPY", params.get("min_d1_bar_count_jpy", 32)))
    return int(by.get("EURUSD", params.get("min_d1_bar_count", 36)))


def spread_guard_for(market: str, params: Dict[str, Any]) -> Tuple[float, float]:
    guards = params.get("max_spread_by_market") or {}
    research = params.get("research_spread_by_market") or {}
    return (
        float(guards.get(market, params.get("max_spread", 0.00024))),
        float(research.get(market, 0.0)),
    )


# ----------------------------------------------------------------------------- strategy
class FXEODTrendFadeStrategy(BaseStrategy):
    id = "strategy_fx_eod_trend_fade"
    name = "FX End-of-Day Trend-Pullback Fade"
    short_name = "FXFADE"
    description = (
        "EURUSD, GBPUSD and USDJPY only (NOT NZDUSD): Mon–Thu, at the 19:15 UTC 15M "
        "close, if the D1 SMA50/200 trend is up and the day has fallen ≥1.1×D1 ATR from "
        "the 00:00 UTC open (mirror for a downtrend), fade that move at the 19:30 open. "
        "Stop 0.75×D1 ATR; no target; flatten 06:00 UTC next morning (one overnight). "
        "PROBATIONARY — start at half book risk."
    )
    version = "1.0"
    markets = list(ALLOWED_MARKETS)
    timeframes = ["15M"]
    min_bars = 300

    base_params: Dict[str, Any] = {
        "server_utc_offset_hours": 0.0,
        "signal_hour_utc": 19,
        "signal_minute_utc": 15,
        # UTC calendar weekdays of the signal bar; Mon=0 … Thu=3 (research dayofweek < 4).
        "max_weekday": 3,
        "d1_session_offset_hours": 22,
        "sma_fast": 50,
        "sma_slow": 200,
        "sma_slow_min_periods": 100,
        "atr_period": 14,
        "day_move_atr": 1.1,
        "stop_atr": 0.75,
        "min_risk_atr": 0.05,        # research ok filter; 0.75-ATR stop always clears it
        "rr_placeholder": 20.0,
        "be_trigger_r": 0.0,
        "be_lock_r": 0.0,
        "hold_business_days": 0,
        "session_close_hour_utc": 6,
        "session_close_minute_utc": 0,
        "max_open_positions": 1,
        "signal_bar_minutes": 15,
        "min_d1_bar_count": 36,
        "min_d1_bar_count_jpy": 32,
        "min_d1_bar_count_by_market": {"EURUSD": 36, "GBPUSD": 36, "USDJPY": 32},
        "max_spread_by_market": {"EURUSD": 0.00024, "GBPUSD": 0.00030, "USDJPY": 0.030},
        "research_spread_by_market": {"EURUSD": 0.00012, "GBPUSD": 0.00015, "USDJPY": 0.015},
        "skip_nfp": False,
        "probationary": True,
        "risk_weight": 0.5,          # half book risk until the edge confirms live
        "management_plan": "FX_EOD_FADE_LOCKED",
        "start_paused": True,
    }
    experiment_variables: Dict[str, Any] = {
        "day_move_atr": {"type": "float", "min": 0.8, "max": 1.3},
        "stop_atr": {"type": "float", "min": 0.4, "max": 0.75},
        "signal_hour_utc": {"type": "int", "min": 18, "max": 19},
    }

    def compute(self, df: pd.DataFrame, params: Dict[str, Any]) -> Dict[str, Any]:
        p = {**self.base_params, **(params or {})}
        base = _to_utc_frame(df, float(p["server_utc_offset_hours"]))
        out = base.copy()

        off_h = int(p["d1_session_offset_hours"])
        d1 = _resample(base, "1D", offset=f"{off_h}h")
        min_count = min_d1_bar_count_for(out["close"], p)
        if len(d1):
            bar_count = base["close"].resample(
                "1D", offset=f"{off_h}h", label="left", closed="left"
            ).count().reindex(d1.index)
            d1 = d1[bar_count.fillna(0) > min_count]

        sma_f = d1["close"].rolling(int(p["sma_fast"]), min_periods=int(p["sma_fast"])).mean()
        sma_s = d1["close"].rolling(
            int(p["sma_slow"]), min_periods=int(p["sma_slow_min_periods"])
        ).mean()
        up = (d1["close"] > sma_f) & (sma_f > sma_s)
        dn = (d1["close"] < sma_f) & (sma_f < sma_s)
        datr = _atr(d1, int(p["atr_period"]))
        hv = pd.DataFrame(
            {
                "ddir": np.where(up, 1.0, np.where(dn, -1.0, 0.0)),
                "datr": datr.values,
            },
            index=d1.index,
        )
        al = _align_completed(hv, pd.Timedelta(days=1), out.index)
        out["ddir"] = al["ddir"].fillna(0.0).values
        out["datr"] = al["datr"].values

        ix = out.index
        day = ix.floor("1D")
        is_open = (ix.hour == 0) & (ix.minute == 0)
        op0 = pd.Series(
            np.where(is_open, out["open"].values, np.nan), index=ix
        ).groupby(day).transform("max")
        out["day_open"] = op0.values
        out["day_move"] = (out["close"] - out["day_open"]) / out["datr"]

        sig_h = int(p["signal_hour_utc"])
        sig_m = int(p["signal_minute_utc"])
        max_wd = int(p["max_weekday"])
        is_signal_bar = (ix.hour == sig_h) & (ix.minute == sig_m) & (ix.dayofweek <= max_wd)
        out["is_signal_bar"] = is_signal_bar

        n = len(out)
        sig = np.zeros(n, dtype=int)
        stop = np.full(n, np.nan)
        close = out["close"].values
        ddir_v = out["ddir"].values
        dmv = out["day_move"].values
        datr_v = out["datr"].values
        ext = float(p["day_move_atr"])
        stop_m = float(p["stop_atr"])
        min_r = float(p["min_risk_atr"])

        for i in range(n):
            if not is_signal_bar[i]:
                continue
            if not np.isfinite(dmv[i]) or not np.isfinite(datr_v[i]) or datr_v[i] <= 0:
                continue
            c = close[i]
            a = datr_v[i]
            if ddir_v[i] > 0 and dmv[i] <= -ext:
                st = c - stop_m * a
                if (c - st) > min_r * a:
                    sig[i], stop[i] = 1, st
            elif ddir_v[i] < 0 and dmv[i] >= ext:
                st = c + stop_m * a
                if (st - c) > min_r * a:
                    sig[i], stop[i] = -1, st

        out["signal"] = sig
        out["signal_stop"] = stop
        risk_abs = (out["close"] - out["signal_stop"]).abs()
        out["signal_target"] = out["close"] + np.sign(sig) * float(p["rr_placeholder"]) * risk_abs
        out["min_d1_bar_count_used"] = min_count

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

    def build_candidate(
        self, state, i, event, df, market, timeframe, params, higher_frames, score_context
    ) -> Optional[Candidate]:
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
        close_h = int(p["session_close_hour_utc"])
        close_m = int(p["session_close_minute_utc"])
        sig_t = pd.DatetimeIndex([state["time_utc"].iloc[i]]) + pd.Timedelta(
            minutes=int(p.get("signal_bar_minutes", 15))
        )
        deadline = exit_deadline_utc(
            sig_t, int(p["hold_business_days"]), close_h, close_m
        )[0]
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
            score_components={"fx_eod_trend_fade_rules": 50.0},
            checks=checks,
            analysis=analysis,
            params={},
            params_version=self.version,
            extra={
                "management_plan": str(p.get("management_plan", "FX_EOD_FADE_LOCKED")),
                "be_trigger_r": 0.0,
                "be_lock_r": 0.0,
                "hold_business_days": int(p["hold_business_days"]),
                "session_close_utc": f"{close_h:02d}:{close_m:02d}",
                "session_close_hour_utc": close_h,
                "session_close_minute_utc": close_m,
                "exit_deadline_utc": str(deadline),
                "no_fixed_tp": True,
                "rr_placeholder": float(p["rr_placeholder"]),
                "max_open_positions": int(p["max_open_positions"]),
                "max_spread": max_sp,
                "research_spread": res_sp,
                "day_open": float(state["day_open"].iloc[i]),
                "day_move": float(state["day_move"].iloc[i]),
                "datr": float(state["datr"].iloc[i]),
                "ddir": float(state["ddir"].iloc[i]),
                "candle_time_utc": str(state["time_utc"].iloc[i]),
                "probationary": bool(p.get("probationary", True)),
                "risk_weight": float(p.get("risk_weight", 0.5)),
                "start_paused": bool(p.get("start_paused", True)),
                "skip_nfp": bool(p.get("skip_nfp", False)),
                "backtest_fill": "next_bar_open",
                "overnight": True,
            },
            metadata={
                "source": (
                    "owner spec 2026-11-02 template; research round13 FX_EOD_TREND_PULLBACK_FADE "
                    "exact: at=19:15 ext=1.1 mode=fade stop=atr 0.75 exit=06:00 trend=dd "
                    "Mon-Thu EURUSD/GBPUSD/USDJPY only, NOT NZDUSD, probationary half-size"
                )
            },
        )

    def calculate_risk(self, df, state, i, direction, params) -> Dict[str, float]:
        entry = float(df["close"].iloc[i])
        sl = float(state["signal_stop"].iloc[i])
        if not np.isfinite(sl):
            return {"entry": entry, "sl": entry, "risk": 0.0}
        return {"entry": entry, "sl": sl, "risk": abs(entry - sl)}

    def calculate_targets(
        self, entry: float, risk: float, direction: str, params: Dict[str, Any]
    ) -> List[float]:
        p = {**self.base_params, **(params or {})}
        sign = 1.0 if direction == "BUY" else -1.0
        return [entry + sign * risk * float(p["rr_placeholder"])]

    def explain_signal(self, state, i, direction, params, extra):
        p = {**self.base_params, **(params or {})}
        buy = direction == "BUY"
        g = lambda k: state[k].iloc[i]
        checks = [
            {
                "label": (
                    f"Signal bar {p['signal_hour_utc']:02d}:{p['signal_minute_utc']:02d} UTC, "
                    f"Mon–Thu"
                ),
                "ok": bool(g("is_signal_bar")),
                "detail": f"bar {g('time_utc')}",
            },
            {
                "label": "D1 trend SMA50/200 aligned",
                "ok": bool(g("ddir") > 0) if buy else bool(g("ddir") < 0),
                "detail": f"ddir={int(g('ddir'))}",
            },
            {
                "label": (
                    f"Day move against the trend ≥ {p['day_move_atr']}×D1 ATR "
                    f"(from 00:00 UTC open)"
                ),
                "ok": bool(g("day_move") <= -p["day_move_atr"]) if buy else bool(g("day_move") >= p["day_move_atr"]),
                "detail": f"day_move={g('day_move'):.3f} open={g('day_open'):.5f}",
            },
            {
                "label": f"Stop = {p['stop_atr']}×D1 ATR from the signal close",
                "ok": True,
                "detail": f"sl={g('signal_stop'):.5f} datr={g('datr'):.5f}",
            },
            {
                "label": "No BE / no trail; flatten 06:00 UTC next morning (one overnight)",
                "ok": True,
                "detail": "engine plan FX_EOD_FADE_LOCKED; probationary half-size",
            },
        ]
        analysis = (
            f"{direction} FX EOD trend-pullback fade: D1 trend agreed and the day had moved "
            f"{g('day_move'):.2f}×ATR from the 00:00 UTC open by the 19:15 close. Stop "
            f"{p['stop_atr']}×D1 ATR; flatten 06:00 UTC next morning. EURUSD/GBPUSD/USDJPY "
            f"only — not NZDUSD. Probationary."
        )
        return checks, analysis

    def tp_rrs(self, params) -> List[float]:
        return [float({**self.base_params, **(params or {})}["rr_placeholder"])]
