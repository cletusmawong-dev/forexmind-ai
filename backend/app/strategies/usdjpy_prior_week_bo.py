"""
FOREXMIND FINAL PACKAGE 2026-11-17  |  READY TO IMPLEMENT  |  rules frozen, verified
ID: strategy_usdjpy_prior_week_bo   SHORT: UJPWB   VERSION: 1.0
PAIR: USDJPY only (never on other pairs)
FEED: CLOSED 15M bars   (all times UTC, bar OPEN times; see guide for broker/server time)
STATUS: LIVE - core leg (regime-dependent: PF 0.6 in 2016-18), risk_weight 1.0, plan USDJPY_PWB_LOCKED
PARAMETERS (frozen, do not tune):
  Level   : previous trading-week high/low (week = Sunday 22:00 UTC to Friday 21:45 UTC)
  Trend   : last completed D1 close>SMA50>SMA200 = longs only, reverse = shorts only
  Entry   : 15M close crosses the prior-week high (long) / low (short); bars opening 00:00-21:45 UTC on Tue-Fri trading days; fill next 15M open; 1 per week
  SL      : tighter of the prior-week opposite level and entry -/+ 0.6 x D1 ATR14   |   TP: none (20R placeholder, ignored)
  BE      : at +0.75R move stop to entry +/- 0.1R   |   Trail: none
  Time exit: 20:45 UTC the same calendar day (next day if the signal is already after 20:45)
  Filters : no NFP skip; spread guard 0.030 (research 0.015); 1 open position
  Risk    : 1 x book risk, subject to the open-risk gate
VERIFIED: run_r12_local_tests.py -> 177/177 trades matched, PF 1.73, +30.6R, WR 57.6%, 0 lookahead mismatches
GUIDE: FOREXMIND_IMPLEMENTATION_GUIDE_FINAL.md (entry/SL/TP/BE/trail/time exit, risk, kill criteria)
------------------------------------------------------------------------------
FOREXMIND strategy module: USDJPY Prior-Week Breakout
(research name: USDJPY_PRIOR_WEEK_BREAKOUT / UJ-PWB, round-12 finalist)
Follows strategies/ STRATEGY MODULE TEMPLATE (owner spec 2026-11-02).
=============================================================================

MARKET / TIMEFRAME: USDJPY only, 15M entries. 1D used for trend + ATR only.

DO NOT enable this module on GBPUSD, EURUSD, NZDUSD, or any other pair. The same
rules have no robust edge there (round-12: median PF 0.97 / 0.79 / 0.88). This is
a USDJPY-only diversifier (~17 trades/yr; daily-R corr with the gold legs ≈ 0.0).

RULES (UTC; closed 15M bars only; bar times = bar OPEN times) — EXACT passing settings
  1. D1 session is 22:00 UTC; drop stub days (min_d1_bar_count=32 on 15M, the
     threshold that reproduces research m5 count>100 on USDJPY exactly).
  2. Trading-day / week clock: tday = (bar_open − 22h).floor('1D') + 1D (same as
     research features()). Week starts on that tday's Monday. A week therefore
     runs Sunday 22:00 UTC → Friday 21:45 UTC. Prior-week high/low = max/min of
     all 15M bars in the previous tday-week (including the 22:00–23:45 session
     opens that are outside the entry window).
  3. Direction = last completed D1 trend (close>SMA50>SMA200 → longs only;
     close<SMA50<SMA200 → shorts only; SMA200 min_periods=100). No trade if flat.
     No ADX.
  4. Entry window: 15M bars whose OPEN hour is in [00:00, 22:00) UTC, AND whose
     tday weekday is Tuesday–Friday (research days=(1,2,3,4)). No Monday-tday
     entries (Sunday 22:00–Monday 21:45). Last possible signal bar opens 21:45.
  5. BUY: 15M close crosses above the prior-week high (close > PWH AND previous
     close ≤ the *current* PWH). SELL: close crosses below the prior-week low.
     First cross of the tday-week only (one trade per week).
  6. SL = the tighter of the prior-week opposite level and
     close ∓ 0.6 × D1 ATR14 (completed-bar align). No fixed TP (20R placeholder;
     locked plan ignores it). Risk must be > min_risk_price (0.008 = PIP×0.8;
     research gate is risk>0).
  7. Management (engine plan USDJPY_PWB_LOCKED, NOT the strategy itself):
       - when price reaches +0.75R, move stop to entry + 0.1R (long) / entry − 0.1R
       - flatten at 20:45 UTC the same calendar day; if the signal-known time
         (bar close) is already ≥ 20:45, flatten at 20:45 the next calendar day
         (research lib10.hold_days(hd=0); 3 overnight holds in the 10y sample)
       - no partials, no trailing, no AI
       - skip entry if live spread > 0.030 (2× research 0.015)
       - one open position

  Friday note: hold_days(hd=0) does not run the "never past Friday 20:45" loop
  (that loop only advances while k < hold_bdays). A Friday signal at or after
  20:45 would theoretically roll to Saturday 20:45; none occurred in 2016–2026.
  Still flatten before the broker weekend if such a signal appears live.

TEMPLATE CONTRACT NOTES: D1 is resampled from 15M inside compute() at the 22:00
UTC session with completed-bar alignment. detect_on_bar only reads state.
higher_frames is unused. Candidate.entry = close of signal bar i. Research filled
at the next 15M open + half spread (0.015), 5m execution, stop-first, stop fill
at the worse of stop/open on gaps. Sessions are UTC. No NFP skip.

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


def trading_day_index(ix: pd.DatetimeIndex) -> pd.DatetimeIndex:
    """Research tday: (bar_open − 22h).floor('1D') + 1D."""
    return (ix - pd.Timedelta(hours=22)).floor("1D") + pd.Timedelta(days=1)


def week_monday(tday: pd.DatetimeIndex) -> pd.DatetimeIndex:
    """Monday of the tday week (research wk = tday − tday.dayofweek)."""
    return tday - pd.to_timedelta(tday.dayofweek, unit="D")


def exit_deadline_utc(ts, hold_bdays: int = 0, hour: int = 20, minute: int = 45) -> pd.DatetimeIndex:
    """Matches research lib10.hold_days. For hold_bdays=0: 20:45 on the signal's
    calendar day, or the next calendar day if the signal is already at/past 20:45.
    The Friday-cap loop only runs while k < hold_bdays, so hd=0 does not cap Friday.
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
class USDJPYPriorWeekBOStrategy(BaseStrategy):
    id = "strategy_usdjpy_prior_week_bo"
    name = "USDJPY Prior-Week Breakout"
    short_name = "UJPWB"
    description = (
        "USDJPY 15M breakout of the previous Mon–Fri week's high/low, only in the D1 "
        "SMA50/200 trend direction. First close that crosses the level between 00:00 and "
        "22:00 UTC on a Tuesday–Friday trading day (22:00 UTC session clock); one trade "
        "per week. Stop = tighter of the opposite weekly level and 0.6×D1 ATR. No fixed "
        "TP: at +0.75R move stop to entry±0.1R; flatten at 20:45 UTC the same day (next "
        "calendar day if the signal is already at/past 20:45). USDJPY only — do not run "
        "on GBPUSD, EURUSD or NZDUSD."
    )
    version = "1.0"
    markets = ["USDJPY"]
    timeframes = ["15M"]
    min_bars = 300

    base_params: Dict[str, Any] = {
        "server_utc_offset_hours": 0.0,
        "trade_start_hour_utc": 0,
        "trade_end_hour_utc": 22,
        # tday weekdays allowed (Mon=0 … Sun=6). Research default days=(1,2,3,4).
        "trade_tday_weekdays": (1, 2, 3, 4),
        "d1_session_offset_hours": 22,
        "sma_fast": 50,
        "sma_slow": 200,
        "sma_slow_min_periods": 100,
        "atr_period": 14,
        "stop_mode": "opp",
        "stop_atr_cap": 0.6,
        "min_risk_price": 0.008,     # PIP*0.8; research gate is risk>0
        "rr_placeholder": 20.0,
        "be_trigger_r": 0.75,
        "be_lock_r": 0.1,
        "hold_business_days": 0,     # same-calendar-day 20:45; roll if signal >= 20:45
        "session_close_hour_utc": 20,
        "session_close_minute_utc": 45,
        "max_signals_per_week": 1,
        "max_open_positions": 1,
        "max_spread": 0.030,         # 2× research 0.015
        "research_spread": 0.015,
        "min_d1_bar_count": 32,      # 15M proxy that matches USDJPY m5 count>100 exactly
        "signal_bar_minutes": 15,
        "skip_nfp": False,
        "management_plan": "USDJPY_PWB_LOCKED",
    }
    experiment_variables: Dict[str, Any] = {
        "stop_atr_cap": {"type": "float", "min": 0.5, "max": 1.5},
        "trade_end_hour_utc": {"type": "int", "min": 17, "max": 22},
        "be_trigger_r": {"type": "float", "min": 0.5, "max": 1.0},
        "hold_business_days": {"type": "int", "min": 0, "max": 2},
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
        tday = trading_day_index(ix)
        wk = week_monday(tday)
        out["tday"] = tday
        out["week_start"] = wk

        # Prior-week high/low: previous tday-week's 15M max/min (research wh.shift(1).reindex(wk)).
        wh = out["high"].groupby(wk).max()
        wl = out["low"].groupby(wk).min()
        out["pwh"] = wh.shift(1).reindex(wk).values
        out["pwl"] = wl.shift(1).reindex(wk).values

        wd = pd.DatetimeIndex(tday).dayofweek
        allowed = tuple(int(x) for x in p["trade_tday_weekdays"])
        in_trade = (
            (ix.hour >= int(p["trade_start_hour_utc"]))
            & (ix.hour < int(p["trade_end_hour_utc"]))
            & np.isin(wd, allowed)
        )

        n = len(out)
        sig = np.zeros(n, dtype=int)
        stop = np.full(n, np.nan)
        close = out["close"].values
        prev = out["close"].shift(1).values
        ddir_v = out["ddir"].values
        pwh = out["pwh"].values
        pwl = out["pwl"].values
        datr_v = out["datr"].values
        minr = float(p["min_risk_price"])
        cap = float(p["stop_atr_cap"])
        max_pw = int(p["max_signals_per_week"])
        week_keys = wk

        cur_wk = None
        used = 0
        for i in range(n):
            w = week_keys[i]
            if w != cur_wk:
                cur_wk, used = w, 0
            if not in_trade[i]:
                continue
            if used >= max_pw:
                continue
            if not np.isfinite(pwh[i]) or not np.isfinite(pwl[i]):
                continue
            if not np.isfinite(prev[i]) or not np.isfinite(datr_v[i]) or datr_v[i] <= 0:
                continue
            c = close[i]
            # Cross of the *current* prior-week level (research: prev close vs hh/ll, not shifted).
            if c > pwh[i] and prev[i] <= pwh[i] and ddir_v[i] > 0:
                st = max(pwl[i], c - cap * datr_v[i])
                if np.isfinite(st) and (c - st) > minr:
                    used += 1
                    sig[i], stop[i] = 1, st
            elif c < pwl[i] and prev[i] >= pwl[i] and ddir_v[i] < 0:
                st = min(pwh[i], c + cap * datr_v[i])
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
            score_components={"usdjpy_prior_week_bo_rules": 50.0},
            checks=checks,
            analysis=analysis,
            params={},
            params_version=self.version,
            extra={
                "management_plan": str(p.get("management_plan", "USDJPY_PWB_LOCKED")),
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
                "max_spread": float(p["max_spread"]),
                "pwh": float(state["pwh"].iloc[i]),
                "pwl": float(state["pwl"].iloc[i]),
                "datr": float(state["datr"].iloc[i]),
                "ddir": float(state["ddir"].iloc[i]),
                "week_start": str(state["week_start"].iloc[i]),
                "candle_time_utc": str(state["time_utc"].iloc[i]),
                "skip_nfp": bool(p.get("skip_nfp", False)),
                "backtest_fill": "next_bar_open",
            },
            metadata={
                "source": (
                    "owner spec 2026-11-02 template; research round12 USDJPY_PRIOR_WEEK_BREAKOUT "
                    "exact: lvl=pw trend=dd win=0-22 stop=opp cap=0.6 hd=0 days=Tue-Fri "
                    "be=0.75/0.1 USDJPY only"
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
                    f"Window {p['trade_start_hour_utc']:02d}:00-"
                    f"{p['trade_end_hour_utc']:02d}:00 UTC, Tue–Fri tday"
                ),
                "ok": bool(g("in_trade_window")),
                "detail": f"bar {g('time_utc')} week={g('week_start')}",
            },
            {
                "label": "D1 trend SMA50/200 aligned",
                "ok": bool(g("ddir") > 0) if buy else bool(g("ddir") < 0),
                "detail": f"ddir={int(g('ddir'))}",
            },
            {
                "label": "15M close crossed the prior-week level",
                "ok": bool(g("close") > g("pwh")) if buy else bool(g("close") < g("pwl")),
                "detail": f"close={g('close'):.5f} PW=[{g('pwl'):.5f}, {g('pwh'):.5f}]",
            },
            {
                "label": f"Stop = tighter of opposite weekly level and {p['stop_atr_cap']}×D1 ATR",
                "ok": True,
                "detail": f"sl={g('signal_stop'):.5f} datr={g('datr'):.5f}",
            },
            {
                "label": (
                    f"BE at +{p['be_trigger_r']}R → entry±{p['be_lock_r']}R; flatten "
                    f"{p['session_close_hour_utc']:02d}:{p['session_close_minute_utc']:02d} UTC "
                    f"(same day, or next if signal already past that time)"
                ),
                "ok": True,
                "detail": "engine plan USDJPY_PWB_LOCKED",
            },
        ]
        analysis = (
            f"{direction} USDJPY prior-week breakout: 15M close crossed last week's "
            f"[{g('pwl'):.3f}, {g('pwh'):.3f}] with D1 SMA50/200 trend. Stop at the tighter "
            f"of the opposite weekly level and {p['stop_atr_cap']}×D1 ATR. No fixed TP — at "
            f"+{p['be_trigger_r']}R move stop to entry±{p['be_lock_r']}R; flatten at "
            f"{p['session_close_hour_utc']:02d}:{p['session_close_minute_utc']:02d} UTC. "
            f"USDJPY only; 1 trade/week."
        )
        return checks, analysis

    def tp_rrs(self, params) -> List[float]:
        return [float({**self.base_params, **(params or {})}["rr_placeholder"])]
