"""
FOREXMIND FINAL PACKAGE 2026-11-17  |  READY TO IMPLEMENT  |  rules frozen, verified
ID: strategy_gold_compression_bo_trail_5m   SHORT: GOLDCB5 (GCB5-T)   VERSION: 1.0
PAIR: XAUUSD only
FEED: CLOSED 5M bars (not 15M)   (all times UTC, bar OPEN times; see guide for broker/server time)
STATUS: LIVE - core leg, risk_weight 1.0, plan GOLD_CB5_LOCKED
PARAMETERS (frozen, do not tune):
  Setup   : last completed D1 (22:00 UTC session) is an inside bar OR NR4; D1 trend close>SMA50>SMA200 = longs only, reverse = shorts only
  Levels  : today 00:00 UTC 5M open +/- 0.75 x stretch (10-day avg of min(open-low, high-open))
  Entry   : first 5M close beyond the trend-side level, bars opening 00:00-15:55 UTC; fill next 5M open; 1 signal per UTC day
  SL      : the opposite level   |   TP: none (20R placeholder, ignored)
  BE      : none   |   Trail: after +1.5R trail 1.0R behind best price (only tightens)
  Time exit: 20:45 UTC on the 2nd business day after entry, never later than Friday 20:45
  Filters : no NFP skip; spread guard 0.50 USD (research 0.35); 1 open position
  Risk    : 1 x book risk (Fast 4.0% / Balanced 1.75% in phase 1), subject to the open-risk gate
VERIFIED: run_r11_local_tests.py -> 322/322 trades matched, PF 1.89, +135.2R, WR 53.4%, 0 lookahead mismatches
GUIDE: FOREXMIND_IMPLEMENTATION_GUIDE_FINAL.md (entry/SL/TP/BE/trail/time exit, risk, kill criteria)
------------------------------------------------------------------------------
FOREXMIND strategy module: Gold Compression-Day Breakout with trailing stop, 5M entry
(research name: GOLD_COMPRESSION_BO_5M_TRAIL / GCB5-T, round-11 core; REPLACES GCB-T)
Follows strategies/ STRATEGY MODULE TEMPLATE (owner spec 2026-11-02).
=============================================================================

MARKET / TIMEFRAME: XAUUSD only, 5M entries (NOT 15M). 1D used for compression + trend only.

TIMEFRAME NOTE: The FOREXMIND template does not forbid 5M — `timeframes` is a declaration,
and detect_signal/backtest walk whatever df is passed. This module MUST be fed CLOSED 5M
bars (bar times = bar OPEN times). Do not run it on 15M bars: that is the older GCB-T
module (strategy_gold_compression_bo_trail). If the engine only schedules 15M jobs, add a
5M feed/job for this id. D1 (22:00 UTC session) is resampled from the 5M df inside compute().

RULES (UTC; closed 5M bars only; bar times = bar OPEN times) — EXACT passing settings
  1. Compression day (last COMPLETED D1, 22:00 UTC session): that D1 bar was an inside bar
     (high < prior high AND low > prior low) OR the narrowest range of the last 4 D1 bars
     including itself (NR4). Trade only the session AFTER that bar has closed.
  2. D1 trend (NO ADX): close>SMA50>SMA200 → longs only; close<SMA50<SMA200 → shorts only;
     no trade if neither. SMA200 min_periods=100. Last completed D1, no extra lag.
  3. Stretch = 10-day average of min(open−low, high−open) on completed D1.
     Levels = today's 00:00 UTC 5M open ± 0.75 × stretch.
  4. Entry window: bars opening 00:00 ... 15:55 UTC (open hour in [0, 16)).
     First 5M close beyond the trend-side level (close > up-level for longs, close < down-level
     for shorts), filled at the NEXT 5M open. One signal per UTC calendar day.
  5. SL = the opposite level. No fixed TP (Candidate.tps holds a far 20R placeholder;
     the locked plan IGNORES it).
  6. Management (engine plan GOLD_CB5_LOCKED, identical rules to GOLD_CBT_LOCKED):
       - NO break-even move
       - once unrealised reaches +1.5R, trail stop 1R behind the best price (long: best high − 1R;
         short: best low + 1R). Trail only tightens, after the bar that first confirms +1.5R
       - otherwise flatten at 20:45 UTC on the 2nd business day after entry
       - never later than Friday 20:45 UTC (Thu entry → Fri 20:45; Fri entry → same day 20:45)
       - one open position (skip new signals while a trade is still open — holds can last 1–2 days)
       - skip entry if live spread > 0.50 USD

TEMPLATE CONTRACT NOTES: same as gold_compression_bo_trail.py, but the working timeframe
is 5M. D1 is resampled from 5M inside compute() at the 22:00 UTC session (research used
m5 count>100 to drop Sunday stubs; min_d1_bar_count=100). detect_on_bar only reads state.
higher_frames is unused. Candidate.entry = close of signal 5M bar i (template).
Research filled at the next 5M open + half spread, stop-first, stop fill at the worse of
stop/open on gaps. Sessions are UTC. NFP skip is NOT applied to this strategy (neutral).

NOT FINANCIAL ADVICE. Past backtest results do not guarantee future results.
"""
from __future__ import annotations
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

from .base import BaseStrategy, Candidate


# ----------------------------------------------------------------------------- helpers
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


def exit_deadline_utc(ts, hold_bdays: int = 2, hour: int = 20, minute: int = 45) -> pd.DatetimeIndex:
    """20:45 UTC on the hold_bdays-th following business day; never past Friday 20:45 UTC.

    Matches research lib10.hold_days: start at 20:45 on the signal's calendar day (or the next
    day if the signal is already past 20:45), then advance one calendar day at a time while
    the current deadline is Mon–Thu and fewer than hold_bdays steps have been taken.
    Thu entry → Fri 20:45; Fri entry → same-day 20:45.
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
class GoldCompressionBOTrail5MStrategy(BaseStrategy):
    id = "strategy_gold_compression_bo_trail_5m"
    name = "Gold Compression-Day Breakout (trailing, 5M entry)"
    short_name = "GOLDCB5"
    description = (
        "XAUUSD 5M stretch breakout the day after a D1 inside bar or NR4, only in the "
        "D1 SMA50/200 trend direction. Levels = 00:00 UTC open ± 0.75 × 10-day stretch. "
        "First 5M close beyond the trend-side level between 00:00 and 16:00 UTC, filled at "
        "the next 5M open; stop at the "
        "opposite level. No break-even and no fixed TP: once +1.5R is reached, trail 1R "
        "behind the best price; otherwise flatten at 20:45 UTC on the 2nd business day "
        "(never later than Friday 20:45 UTC). One trade at a time."
    )
    version = "1.0"
    markets = ["XAUUSD"]
    timeframes = ["5M"]
    min_bars = 300

    base_params: Dict[str, Any] = {
        "server_utc_offset_hours": 0.0,
        "day_open_hour_utc": 0,
        "day_open_minute_utc": 0,
        "trade_end_hour_utc": 16,
        "d1_session_offset_hours": 22,
        "sma_fast": 50,
        "sma_slow": 200,
        "sma_slow_min_periods": 100,
        "stretch_lookback": 10,
        "k_stretch": 0.75,
        "comp_mode": "any",          # inside bar OR NR4 — EXACT
        "stop_mode": "opp",
        "min_risk_price": 0.08,
        "rr_placeholder": 20.0,      # far TP; locked plan ignores it
        # Management (engine plan GOLD_CBT_LOCKED)
        "be_trigger_r": 0.0,         # NO break-even
        "trail_start_r": 1.5,        # EXACT: arm trail at +1.5R
        "trail_dist_r": 1.0,         # EXACT: trail 1R behind best
        "hold_business_days": 2,     # 20:45 UTC on the 2nd business day
        "session_close_hour_utc": 20,
        "session_close_minute_utc": 45,
        "max_signals_per_day": 1,
        "max_open_positions": 1,
        "max_spread_usd": 0.50,
        "research_spread_usd": 0.35,
        "min_d1_bar_count": 100,     # exact research: drop D1 buckets with m5 count<=100
        "signal_bar_minutes": 5,
    }
    # Offline research ONLY. Live must keep base_params frozen.
    experiment_variables: Dict[str, Any] = {
        "k_stretch": {"type": "float", "min": 0.5, "max": 1.0},
        "trail_start_r": {"type": "float", "min": 1.0, "max": 2.0},
        "trail_dist_r": {"type": "float", "min": 0.75, "max": 1.5},
        "hold_business_days": {"type": "int", "min": 1, "max": 2},
        "trade_end_hour_utc": {"type": "int", "min": 15, "max": 17},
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

        sma_f = d1["close"].rolling(int(p["sma_fast"]), min_periods=int(p["sma_fast"])).mean()
        sma_s = d1["close"].rolling(
            int(p["sma_slow"]), min_periods=int(p["sma_slow_min_periods"])
        ).mean()
        up = (d1["close"] > sma_f) & (sma_f > sma_s)
        dn = (d1["close"] < sma_f) & (sma_f < sma_s)
        rng = d1["high"] - d1["low"]
        nr4 = rng <= rng.rolling(4).min()
        idb = (d1["high"] < d1["high"].shift(1)) & (d1["low"] > d1["low"].shift(1))
        mode = str(p["comp_mode"])
        if mode == "nr4":
            flag = nr4
        elif mode == "id":
            flag = idb
        else:
            flag = nr4 | idb
        stretch = np.minimum(d1["high"] - d1["open"], d1["open"] - d1["low"]).rolling(
            int(p["stretch_lookback"])
        ).mean()

        hv = pd.DataFrame(
            {
                "ddir": np.where(up, 1.0, np.where(dn, -1.0, 0.0)),
                "comp": flag.astype(float).values,
                "stretch": stretch.values,
            },
            index=d1.index,
        )
        al = _align_completed(hv, pd.Timedelta(days=1), out.index)
        out["ddir"] = al["ddir"].fillna(0.0).values
        out["comp"] = al["comp"].fillna(0.0).values
        out["stretch"] = al["stretch"].values

        # 00:00 UTC session open, grouped by calendar UTC day
        ix = out.index
        is_open = (ix.hour == int(p["day_open_hour_utc"])) & (
            ix.minute == int(p["day_open_minute_utc"])
        )
        day = ix.floor("1D")
        op0 = pd.Series(np.where(is_open, out["open"].values, np.nan), index=ix).groupby(
            day
        ).transform("max")
        out["day_open"] = op0.values
        k = float(p["k_stretch"])
        out["up_lvl"] = out["day_open"] + k * out["stretch"]
        out["dn_lvl"] = out["day_open"] - k * out["stretch"]

        tod_h = ix.hour
        in_trade = (tod_h >= int(p["day_open_hour_utc"])) & (tod_h < int(p["trade_end_hour_utc"]))
        dates = ix.date
        n = len(out)
        sig = np.zeros(n, dtype=int)
        stop = np.full(n, np.nan)
        close = out["close"].values
        ddir_v = out["ddir"].values
        comp_v = out["comp"].values
        up_lvl = out["up_lvl"].values
        dn_lvl = out["dn_lvl"].values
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
            if not (comp_v[i] > 0.5):
                continue
            if not np.isfinite(up_lvl[i]) or not np.isfinite(dn_lvl[i]):
                continue
            c = close[i]
            if c > up_lvl[i] and ddir_v[i] > 0:
                st = dn_lvl[i]
                if np.isfinite(st) and c - st > minr:
                    used += 1
                    sig[i], stop[i] = 1, st
            elif c < dn_lvl[i] and ddir_v[i] < 0:
                st = up_lvl[i]
                if np.isfinite(st) and st - c > minr:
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
        # Deadline is computed from the signal-known time (bar close = open+5m), as in research.
        sig_t = pd.DatetimeIndex([state["time_utc"].iloc[i]]) + pd.Timedelta(minutes=int(p.get("signal_bar_minutes", 5)))
        deadline = exit_deadline_utc(
            sig_t, int(p["hold_business_days"]), close_h, close_m
        )[0]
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
            score_components={"gold_compression_bo_trail_5m_rules": 50.0},
            checks=checks,
            analysis=analysis,
            params={},
            params_version=self.version,
            extra={
                "management_plan": "GOLD_CB5_LOCKED",
                "be_trigger_r": 0.0,
                "trail_start_r": float(p["trail_start_r"]),
                "trail_dist_r": float(p["trail_dist_r"]),
                "hold_business_days": int(p["hold_business_days"]),
                "session_close_utc": f"{close_h:02d}:{close_m:02d}",
                "session_close_hour_utc": close_h,
                "session_close_minute_utc": close_m,
                "exit_deadline_utc": str(deadline),
                "no_fixed_tp": True,
                "rr_placeholder": float(p["rr_placeholder"]),
                "max_open_positions": int(p["max_open_positions"]),
                "max_spread_usd": float(p["max_spread_usd"]),
                "day_open": float(state["day_open"].iloc[i]),
                "up_lvl": float(state["up_lvl"].iloc[i]),
                "dn_lvl": float(state["dn_lvl"].iloc[i]),
                "stretch": float(state["stretch"].iloc[i]),
                "ddir": float(state["ddir"].iloc[i]),
                "candle_time_utc": str(state["time_utc"].iloc[i]),
                "backtest_fill": "next_bar_open",
                "friday_flatten_utc": f"{close_h:02d}:{close_m:02d}",
            },
            metadata={
                "source": (
                    "owner spec 2026-11-02 template; research round11 GOLD_COMPRESSION_BO_5M_TRAIL "
                    "exact: k=0.75 comp=any trend=dd 5M close, next 5M open, no BE trail 1.5/1.0 hold=2d cap Friday 20:45"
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
                "label": f"Entry window {p['day_open_hour_utc']:02d}:00-{p['trade_end_hour_utc']:02d}:00 UTC",
                "ok": bool(g("in_trade_window")),
                "detail": f"bar {g('time_utc')}",
            },
            {
                "label": "D1 compression (inside bar or NR4), last completed D1",
                "ok": bool(g("comp") > 0.5),
                "detail": f"comp={g('comp')}",
            },
            {
                "label": "D1 trend SMA50/200 aligned (no ADX)",
                "ok": bool(g("ddir") > 0) if buy else bool(g("ddir") < 0),
                "detail": f"ddir={int(g('ddir'))}",
            },
            {
                "label": "Close beyond stretch level",
                "ok": bool(g("close") > g("up_lvl")) if buy else bool(g("close") < g("dn_lvl")),
                "detail": (
                    f"close={g('close'):.2f} open={g('day_open'):.2f} "
                    f"up={g('up_lvl'):.2f} dn={g('dn_lvl'):.2f} stretch={g('stretch'):.2f}"
                ),
            },
            {
                "label": (
                    f"No BE; trail {p['trail_dist_r']}R after +{p['trail_start_r']}R; "
                    f"flatten 20:45 UTC on +{p['hold_business_days']} bday (cap Fri 20:45)"
                ),
                "ok": True,
                "detail": "engine plan GOLD_CB5_LOCKED",
            },
        ]
        analysis = (
            f"{direction} gold compression-day breakout: last completed D1 was an inside bar "
            f"or NR4, 15M close broke the 00:00 UTC open ± {p['k_stretch']}×stretch level with "
            f"D1 SMA50/200 trend. Stop at the opposite level. No fixed TP and no BE — at "
            f"+{p['trail_start_r']}R trail {p['trail_dist_r']}R behind best; else flatten at "
            f"20:45 UTC on the {p['hold_business_days']}nd business day, never past Friday "
            f"20:45 UTC. One trade at a time."
        )
        return checks, analysis

    def tp_rrs(self, params) -> List[float]:
        return [float({**self.base_params, **(params or {})}["rr_placeholder"])]
