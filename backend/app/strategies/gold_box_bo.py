"""
FOREXMIND FINAL PACKAGE 2026-11-17  |  READY TO IMPLEMENT  |  rules frozen, verified
ID: strategy_gold_box_bo   SHORT: GOLDBOX   VERSION: 1.0
PAIR: XAUUSD only
FEED: CLOSED 15M bars   (all times UTC, bar OPEN times; see guide for broker/server time)
STATUS: LIVE - core leg (low frequency, small edge), risk_weight 1.0, plan GOLD_BOX_LOCKED
PARAMETERS (frozen, do not tune):
  Box     : high/low of the last 5 COMPLETED D1 bars (22:00 UTC session); box height must be <= 2.5 x D1 ATR14
  Trend   : last completed D1 close>SMA50>SMA200 = longs only, reverse = shorts only
  Entry   : 15M close crosses the box high (long) / low (short), bars opening 07:00-16:45 UTC; fill next 15M open; first cross of the day only
  SL      : midpoint of the box   |   TP: none (20R placeholder, ignored)
  BE      : at +0.75R move stop to entry +/- 0.1R   |   Trail: none
  Time exit: 20:45 UTC on the next business day, never later than Friday 20:45
  Filters : no NFP skip; spread guard 0.50 USD; 1 open position
  Risk    : 1 x book risk, subject to the open-risk gate
VERIFIED: run_r11_local_tests.py -> 172/172 trades matched, PF 1.44, +18.5R, WR 54.1%, 0 lookahead mismatches
GUIDE: FOREXMIND_IMPLEMENTATION_GUIDE_FINAL.md (entry/SL/TP/BE/trail/time exit, risk, kill criteria)
------------------------------------------------------------------------------
FOREXMIND strategy module: Gold N-day Box Breakout
(research name: GOLD_BOX_BREAKOUT / VEX-AU; round-11 borderline add-on, promoted to
 round-12 CORE portfolio with GCB5-T, GARB-N, GTD-T-N and UJ-PWB)
Follows strategies/ STRATEGY MODULE TEMPLATE (owner spec 2026-11-02).
=============================================================================

MARKET / TIMEFRAME: XAUUSD only, 15M entries. 1D used for the box + trend only.

STATUS: CORE in the round-12 portfolio (XAUUSD + USDJPY). No longer an optional
add-on. The edge is still small (IS WR 48%, +18.5R / 10y, corr 0.20–0.22 with
GCB/GARB) — run it with the rest of the CORE book and follow the go-live checklist
in FOREXMIND_IMPLEMENTATION_GUIDE_FINAL.md. Do not apply an NFP skip — the adopted
research CSV is without -N. The EURJPY box sibling is NOT in the R12 book.

RULES (UTC; closed 15M bars only; bar times = bar OPEN times) — EXACT passing settings
  1. D1 session is 22:00 UTC; drop stub days (min_d1_bar_count on the working timeframe).
  2. Box = high/low of the last `box_days` (5) COMPLETED D1 bars (rolling max/min, then
     completed-bar align). Trade only if box height ≤ 2.5 × D1 ATR14 (SMA of true range).
  3. D1 trend (close vs SMA50 vs SMA200, SMA200 min_periods=100) sets direction:
     uptrend → longs only; downtrend → shorts only; neither → no trade.
  4. Entry window: bars opening 07:00 ... 16:45 UTC (open hour in [7, 17)).
  5. BUY: 15M close crosses above the box high (close > box high AND previous close ≤
     the *current* box high). SELL: close crosses below the box low. First cross of the
     UTC calendar day only.
  6. SL = midpoint of the box. No fixed TP (20R placeholder; locked plan ignores it).
  7. Management (engine plan GOLD_BOX_LOCKED, NOT the strategy itself):
       - when price reaches +0.75R, move stop to entry + 0.1R (long) / entry − 0.1R (short)
       - flatten at 20:45 UTC on the next business day, never later than Friday 20:45 UTC
       - no partials, no trailing, no AI
       - skip entry if live spread > 0.50 USD

TEMPLATE CONTRACT NOTES: D1 is resampled from 15M inside compute() at the 22:00 UTC
session with completed-bar alignment. detect_on_bar only reads state. higher_frames is
unused. Candidate.entry = close of signal bar i. Research filled at the next 15M open +
half spread (0.35), 5m execution, stop-first, stop fill at the worse of stop/open on gaps.
Sessions are UTC.

NOT FINANCIAL ADVICE. Past backtest results do not guarantee future results.
"""
from __future__ import annotations
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

from .base import BaseStrategy, Candidate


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


def exit_deadline_utc(ts, hold_bdays: int = 1, hour: int = 20, minute: int = 45) -> pd.DatetimeIndex:
    """20:45 UTC on the hold_bdays-th following business day; never past Friday 20:45 UTC.

    Matches research lib10.hold_days.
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


# ----------------------------------------------------------------------------- strategy
class GoldBoxBOStrategy(BaseStrategy):
    id = "strategy_gold_box_bo"
    name = "Gold N-day Box Breakout"
    short_name = "GOLDBOX"
    description = (
        "XAUUSD 15M breakout of a tight 5-day D1 box: trade only when the last 5 completed "
        "D1 bars span ≤ 2.5×D1 ATR14, in the D1 SMA50/200 trend direction. First 15M close "
        "that crosses the box between 07:00 and 17:00 UTC; stop at the box midpoint. No "
        "fixed TP: at +0.75R move stop to entry±0.1R; flatten at 20:45 UTC on the next "
        "business day (never later than Friday 20:45 UTC). Round-12 CORE (small-edge gold box)."
    )
    version = "1.0"
    markets = ["XAUUSD"]
    timeframes = ["15M"]
    min_bars = 300

    base_params: Dict[str, Any] = {
        "server_utc_offset_hours": 0.0,
        "trade_start_hour_utc": 7,
        "trade_end_hour_utc": 17,
        "d1_session_offset_hours": 22,
        "box_days": 5,
        "tight_atr_mult": 2.5,
        "atr_period": 14,
        "sma_fast": 50,
        "sma_slow": 200,
        "sma_slow_min_periods": 100,
        "stop_mode": "mid",
        "min_risk_price": 0.08,      # research PIP*0.8 for XAUUSD; research gate is risk>0
        "rr_placeholder": 20.0,
        "be_trigger_r": 0.75,
        "be_lock_r": 0.1,
        "hold_business_days": 1,
        "session_close_hour_utc": 20,
        "session_close_minute_utc": 45,
        "max_signals_per_day": 1,
        "max_open_positions": 1,
        "max_spread_usd": 0.50,
        "research_spread_usd": 0.35,
        "min_d1_bar_count": 25,      # 15M proxy for research m5 count>100
        "skip_nfp": False,           # adopted research CSV has no NFP skip
        "signal_bar_minutes": 15,
        "management_plan": "GOLD_BOX_LOCKED",
        "start_paused": False,  # CORE leg: live from the start (go-live checklist in the final guide)
    }
    experiment_variables: Dict[str, Any] = {
        "box_days": {"type": "int", "min": 3, "max": 8},
        "tight_atr_mult": {"type": "float", "min": 2.0, "max": 3.0},
        "be_trigger_r": {"type": "float", "min": 0.5, "max": 1.0},
        "hold_business_days": {"type": "int", "min": 1, "max": 2},
    }

    def compute(self, df: pd.DataFrame, params: Dict[str, Any]) -> Dict[str, Any]:
        p = {**self.base_params, **(params or {})}
        base = _to_utc_frame(df, float(p["server_utc_offset_hours"]))
        out = base.copy()

        off_h = int(p["d1_session_offset_hours"])
        d1 = _resample(base, "1D", offset=f"{off_h}h")
        if len(d1):
            bar_count = base["close"].resample(
                "1D", offset=f"{off_h}h", label="left", closed="left"
            ).count().reindex(d1.index)
            d1 = d1[bar_count.fillna(0) > int(p["min_d1_bar_count"])]

        nd = int(p["box_days"])
        sma_f = d1["close"].rolling(int(p["sma_fast"]), min_periods=int(p["sma_fast"])).mean()
        sma_s = d1["close"].rolling(
            int(p["sma_slow"]), min_periods=int(p["sma_slow_min_periods"])
        ).mean()
        up = (d1["close"] > sma_f) & (sma_f > sma_s)
        dn = (d1["close"] < sma_f) & (sma_f < sma_s)
        bh = d1["high"].rolling(nd).max()
        bl = d1["low"].rolling(nd).min()
        a = _atr(d1, int(p["atr_period"]))
        tight = (bh - bl) <= (float(p["tight_atr_mult"]) * a)

        hv = pd.DataFrame(
            {
                "ddir": np.where(up, 1.0, np.where(dn, -1.0, 0.0)),
                "box_high": bh.values,
                "box_low": bl.values,
                "tight": tight.astype(float).values,
            },
            index=d1.index,
        )
        al = _align_completed(hv, pd.Timedelta(days=1), out.index)
        out["ddir"] = al["ddir"].fillna(0.0).values
        out["box_high"] = al["box_high"].values
        out["box_low"] = al["box_low"].values
        out["tight"] = al["tight"].fillna(0.0).values

        ix = out.index
        in_trade = (ix.hour >= int(p["trade_start_hour_utc"])) & (
            ix.hour < int(p["trade_end_hour_utc"])
        )
        dates = ix.date
        n = len(out)
        sig = np.zeros(n, dtype=int)
        stop = np.full(n, np.nan)
        close = out["close"].values
        prev = out["close"].shift(1).values
        ddir_v = out["ddir"].values
        bh_v = out["box_high"].values
        bl_v = out["box_low"].values
        tight_v = out["tight"].values
        minr = float(p["min_risk_price"])
        cap = int(p["max_signals_per_day"])

        cur_day = None
        used = 0
        for i in range(n):
            d = dates[i]
            if d != cur_day:
                cur_day, used = d, 0
            if not in_trade[i]:
                continue
            if used >= cap:
                continue
            if not (tight_v[i] > 0.5):
                continue
            if not np.isfinite(bh_v[i]) or not np.isfinite(bl_v[i]):
                continue
            if not np.isfinite(prev[i]):
                continue
            c = close[i]
            # Cross of the *current* box (research: prev close vs BH/BL, not shifted BH/BL).
            if c > bh_v[i] and prev[i] <= bh_v[i] and ddir_v[i] > 0:
                st = 0.5 * (bh_v[i] + bl_v[i])
                if np.isfinite(st) and (c - st) > minr:
                    used += 1
                    sig[i], stop[i] = 1, st
            elif c < bl_v[i] and prev[i] >= bl_v[i] and ddir_v[i] < 0:
                st = 0.5 * (bh_v[i] + bl_v[i])
                if np.isfinite(st) and (st - c) > minr:
                    used += 1
                    sig[i], stop[i] = -1, st

        out["in_trade_window"] = in_trade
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

    def build_candidate(
        self, state, i, event, df, market, timeframe, params, higher_frames, score_context
    ) -> Optional[Candidate]:
        p = {**self.base_params, **(params or {})}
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
        plan = str(p.get("management_plan", "GOLD_BOX_LOCKED"))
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
            score_components={f"{self.short_name.lower()}_box_bo_rules": 50.0},
            checks=checks,
            analysis=analysis,
            params={},
            params_version=self.version,
            extra={
                "management_plan": plan,
                "be_trigger_r": float(p["be_trigger_r"]),
                "be_lock_r": float(p["be_lock_r"]),
                "hold_business_days": int(p["hold_business_days"]),
                "session_close_utc": f"{close_h:02d}:{close_m:02d}",
                "session_close_hour_utc": close_h,
                "session_close_minute_utc": close_m,
                "exit_deadline_utc": str(deadline),
                "no_fixed_tp": True,
                "rr_placeholder": float(p["rr_placeholder"]),
                "max_open_positions": int(p["max_open_positions"]),
                "max_spread_usd": float(p["max_spread_usd"]),
                "box_high": float(state["box_high"].iloc[i]),
                "box_low": float(state["box_low"].iloc[i]),
                "ddir": float(state["ddir"].iloc[i]),
                "candle_time_utc": str(state["time_utc"].iloc[i]),
                "skip_nfp": bool(p.get("skip_nfp", False)),
                "start_paused": bool(p.get("start_paused", False)),
                "backtest_fill": "next_bar_open",
                "friday_flatten_utc": f"{close_h:02d}:{close_m:02d}",
            },
            metadata={
                "source": (
                    "owner spec 2026-11-02 template; research round11 GOLD_BOX_BREAKOUT "
                    "exact: nd=5 c=2.5 trend=dd win=7-17 stop=mid hd=1 be=0.75/0.1 no NFP skip"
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
        height = g("box_high") - g("box_low")
        plan = str(p.get("management_plan", "GOLD_BOX_LOCKED"))
        checks = [
            {
                "label": (
                    f"Breakout window {p['trade_start_hour_utc']:02d}:00-"
                    f"{p['trade_end_hour_utc']:02d}:00 UTC"
                ),
                "ok": bool(g("in_trade_window")),
                "detail": f"bar {g('time_utc')}",
            },
            {
                "label": f"Tight {p['box_days']}-day D1 box (height ≤ {p['tight_atr_mult']}×ATR14)",
                "ok": bool(g("tight") > 0.5),
                "detail": f"box=[{g('box_low'):.5f}, {g('box_high'):.5f}] height={height:.5f}",
            },
            {
                "label": "D1 trend SMA50/200 aligned",
                "ok": bool(g("ddir") > 0) if buy else bool(g("ddir") < 0),
                "detail": f"ddir={int(g('ddir'))}",
            },
            {
                "label": "15M close crossed the box",
                "ok": bool(g("close") > g("box_high")) if buy else bool(g("close") < g("box_low")),
                "detail": f"close={g('close'):.5f}",
            },
            {
                "label": "Stop = box midpoint",
                "ok": True,
                "detail": f"sl={g('signal_stop'):.5f}",
            },
            {
                "label": (
                    f"BE at +{p['be_trigger_r']}R → entry±{p['be_lock_r']}R; flatten "
                    f"{p['session_close_hour_utc']:02d}:{p['session_close_minute_utc']:02d} UTC "
                    f"next business day (cap Friday)"
                ),
                "ok": True,
                "detail": f"engine plan {plan}",
            },
        ]
        analysis = (
            f"{direction} box breakout: 15M close crossed the tight {p['box_days']}-day D1 box "
            f"with D1 SMA50/200 trend. Stop at the midpoint. No fixed TP — at "
            f"+{p['be_trigger_r']}R move stop to entry±{p['be_lock_r']}R; flatten at "
            f"{p['session_close_hour_utc']:02d}:{p['session_close_minute_utc']:02d} UTC on the "
            f"{p['hold_business_days']}st business day, never past Friday "
            f"{p['session_close_hour_utc']:02d}:{p['session_close_minute_utc']:02d} UTC."
        )
        return checks, analysis

    def tp_rrs(self, params) -> List[float]:
        return [float({**self.base_params, **(params or {})}["rr_placeholder"])]
