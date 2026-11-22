"""
FOREXMIND FINAL PACKAGE 2026-11-17  |  READY TO IMPLEMENT  |  rules frozen, verified
ID: strategy_gold_ny_trendday_orb_trail   SHORT: GOLDTDT (GTD-T-N)   VERSION: 1.1
PAIR: XAUUSD only
FEED: CLOSED 15M bars (1H and 1D used for filters)   (all times UTC, bar OPEN times; see guide for broker/server time)
STATUS: LIVE - core leg (weak edge), risk_weight 1.0, plan GOLD_TDT_LOCKED
PARAMETERS (frozen, do not tune):
  Range   : opening range = 15M bars opening 13:30 and 13:45 UTC; height must be 0.35-2.8 x 15M ATR14
  Filters : D1 regime aligned AND D1 ADX14>=20 (bar two back); D1 trend agrees; day move >=0.5 x D1 ATR from 00:00 UTC open; H1 close on the right side of EMA20
  Entry   : first 15M close beyond the OR, bars opening 14:00-15:45 UTC; fill next 15M open; 1 per day (a rejected break still uses the day)
  SL      : other side of the OR, capped at 1.2 x 15M ATR from the signal close
  TP      : 3.0R (single target, close 100%)   |   BE: none   |   Trail: after +1.5R trail 1.0R behind best price
  Time exit: max 24 completed 15M bars (6 hours)
  Filters : SKIP NFP days (skip_nfp=True); spread guard 0.50 USD; 1 open position
  Risk    : 1 x book risk, subject to the open-risk gate
VERIFIED: run_r11_local_tests.py -> 155/155 trades matched, PF 1.58, +40.7R, WR 53.5%, 0 lookahead mismatches
GUIDE: FOREXMIND_IMPLEMENTATION_GUIDE_FINAL.md (entry/SL/TP/BE/trail/time exit, risk, kill criteria)
------------------------------------------------------------------------------
FOREXMIND strategy module: Gold NY Trend-Day ORB with trailing stop
(research name: GOLD_NY_TRENDDAY_ORB_TRAIL_NONFP / GTD-T-N, round-11 core;
 previous behaviour GOLD_NY_TRENDDAY_ORB_TRAIL / GTD-T is skip_nfp=False)
Follows strategies/ STRATEGY MODULE TEMPLATE (owner spec 2026-11-02).
=============================================================================

MARKET / TIMEFRAME: XAUUSD only, 15M entries. 1H and 1D used for filters only.

RULES (UTC; closed 15M bars only; bar times = bar OPEN times) — EXACT passing settings
  1. Opening range (OR) = high/low of the 15M bars opening 13:30 and 13:45 UTC (13:30–14:00).
  2. Breakout window: bars opening 14:00 ... 15:45 UTC (open time in [14:00, 16:00)).
  3. Range sanity: 0.35*ATR14 <= OR height <= 2.8*ATR14 (ATR14 of the signal bar, 15M).
  4. D1 regime (22:00 UTC session): close/SMA50/SMA200 aligned AND D1 ADX14 >= 20, using the
     D1 bar TWO bars back (reg.shift(1) then completed-bar align — research "reg2").
  5. D1 trend agrees (last COMPLETED D1, no extra lag): long only if close>SMA50>SMA200,
     short only if close<SMA50<SMA200.
  6. Day move: by the signal bar, gold has already moved ≥ 0.5 × D1 ATR from the 00:00 UTC
     open in the trade direction.
  7. H1 gate: last completed H1 close on the same side of H1 EMA20 (long: close > EMA20).
  8. First 15M close beyond the OR with the H1 gate (and range/regime already passed)
     consumes the day even if the D1-trend or day-move filter then rejects it — no
     later break that day is taken. One signal per UTC calendar day.
  9. SL = other side of the OR, capped at 1.2 × 15M ATR from the signal close.
     TP = entry + 3.0 × risk (single target, close 100%).
 10. Management (engine plan GOLD_TDT_LOCKED):
       - NO break-even move
       - once unrealised reaches +1.5R, trail stop 1R behind the best price (only tightens)
       - 3R target still live; max hold 24 completed 15M bars (6h)
       - one open position; skip entry if live spread > 0.50 USD
       - research has no Friday-20:45 flatten (a 16:00 fill can run to 22:00 UTC)
 11. NFP skip (round-11 default skip_nfp=True): do not emit a signal whose entry
     (next 15M open) falls on a rule-derived BLS Employment Situation (NFP) date.
     Same calendar as gold_asia_range_bo.py / nfp_calendar.py (Friday 3 weeks after
     the CES reference-week Friday, NYD rolled; NOT a simple first-Friday list).
     Set skip_nfp=False to restore the pre-round-11 / GTD-T behaviour (required for
     the existing 163-trade match test).

TEMPLATE CONTRACT NOTES: same as gold_ny_orb.py / gold_asia_range_bo.py. 1H is resampled
from 15M at midnight UTC hours; 1D at the 22:00 UTC session; completed-bar alignment, no
lookahead. Candidate.entry = close of signal bar i. Research filled at next bar open +
half spread, 5m execution, stop-first, stop fill at the worse of stop/open on gaps.
NFP dates come from strategies/nfp_calendar.py (and calendars/nfp_dates.json).

NOT FINANCIAL ADVICE. Past backtest results do not guarantee future results.
"""
from __future__ import annotations
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

from .base import BaseStrategy, Candidate
from .nfp_calendar import nfp_mask


# ----------------------------------------------------------------------------- helpers
def _ema(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(span=n, adjust=False).mean()


def _atr(df: pd.DataFrame, n: int = 14) -> pd.Series:
    pc = df["close"].shift(1)
    tr = pd.concat(
        [df["high"] - df["low"], (df["high"] - pc).abs(), (df["low"] - pc).abs()],
        axis=1,
    ).max(axis=1)
    return tr.rolling(n, min_periods=n).mean()


def _adx(df: pd.DataFrame, n: int = 14) -> pd.Series:
    up = df["high"].diff()
    dn = -df["low"].diff()
    plus_dm = np.where((up > dn) & (up > 0), up, 0.0)
    minus_dm = np.where((dn > up) & (dn > 0), dn, 0.0)
    atr_n = _atr(df, 1).rolling(n, min_periods=n).mean()
    plus_di = 100 * pd.Series(plus_dm, index=df.index).rolling(n, min_periods=n).mean() / atr_n
    minus_di = 100 * pd.Series(minus_dm, index=df.index).rolling(n, min_periods=n).mean() / atr_n
    dx = (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, np.nan) * 100
    return dx.rolling(n, min_periods=n).mean()


def _to_utc_frame(df: pd.DataFrame, offset_hours: float = 0.0) -> pd.DataFrame:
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
    v = htf_values.copy()
    v["_avail"] = v.index + period
    v = v.sort_values("_avail")
    left = pd.DataFrame({"_t": ltf_index})
    merged = pd.merge_asof(left, v, left_on="_t", right_on="_avail", direction="backward")
    merged.index = ltf_index
    return merged.drop(columns=["_t", "_avail"])


# ----------------------------------------------------------------------------- strategy
class GoldNYTrendDayORBTrailStrategy(BaseStrategy):
    id = "strategy_gold_ny_trendday_orb_trail"
    name = "Gold NY Trend-Day Opening Range Breakout (trailing)"
    short_name = "GOLDTDT"
    description = (
        "XAUUSD 15M breakout of the 13:30–14:00 UTC New York opening range, only on D1 "
        "trend days (SMA50/200 aligned + ADX≥20 two bars back, last completed D1 trend "
        "agrees, and the day has already moved ≥0.5×D1 ATR from the 00:00 UTC open) with "
        "the last completed H1 close on the same side of H1 EMA20. Stop at the other side "
        "of the range capped at 1.2×15M ATR; target 3R. No break-even: once +1.5R is "
        "reached, trail 1R behind the best price; close after 24 bars (6h) if neither the "
        "trail nor 3R is hit. One trade per day. Skip NFP release days by default."
    )
    version = "1.1"
    markets = ["XAUUSD"]
    timeframes = ["15M"]
    min_bars = 300

    base_params: Dict[str, Any] = {
        "server_utc_offset_hours": 0.0,
        "or_start_hour_utc": 13,
        "or_start_minute_utc": 30,
        "or_minutes": 30,
        "trade_end_hour_utc": 16,
        "atr_period": 14,
        "range_min_atr": 0.35,
        "range_max_atr": 2.8,
        "stop_max_atr": 1.2,
        "min_risk_price": 0.08,
        "rr": 3.0,                     # EXACT: 3R target
        "max_signals_per_day": 1,
        "max_hold_bars": 24,           # 6h
        "h1_ema": 20,
        "day_move_atr": 0.5,           # EXACT: ≥0.5 × D1 ATR from 00:00 open
        "d1_session_offset_hours": 22,
        "sma_fast": 50,
        "sma_slow": 200,
        "sma_slow_min_periods": 100,
        "regime_adx_period": 14,
        "regime_adx_min": 20.0,
        "regime_extra_lag_bars": 1,    # "two bars back" = reg2
        "use_regime_filter": True,
        "require_ddir": True,
        # Management (engine plan GOLD_TDT_LOCKED)
        "be_trigger_r": 0.0,           # NO break-even
        "trail_start_r": 1.5,
        "trail_dist_r": 1.0,
        "max_open_positions": 1,
        "max_spread_usd": 0.50,
        "research_spread_usd": 0.35,
        "min_d1_bar_count": 25,
        # Round-11 NFP skip (UTC calendar date of the entry / next-bar open).
        # False restores the round-10 GOLD_NY_TRENDDAY_ORB_TRAIL trade list exactly.
        "skip_nfp": True,
    }
    experiment_variables: Dict[str, Any] = {
        "rr": {"type": "float", "min": 2.0, "max": 3.0},
        "day_move_atr": {"type": "float", "min": 0.35, "max": 0.75},
        "trail_start_r": {"type": "float", "min": 1.0, "max": 2.0},
        "trail_dist_r": {"type": "float", "min": 0.75, "max": 1.5},
        "stop_max_atr": {"type": "float", "min": 0.8, "max": 1.6},
        "max_hold_bars": {"type": "int", "min": 16, "max": 32},
        "regime_adx_min": {"type": "float", "min": 15.0, "max": 28.0},
    }

    def compute(self, df: pd.DataFrame, params: Dict[str, Any]) -> Dict[str, Any]:
        p = {**self.base_params, **(params or {})}
        base = _to_utc_frame(df, float(p["server_utc_offset_hours"]))
        out = base.copy()
        out["atr"] = _atr(out, int(p["atr_period"]))

        # H1 (midnight UTC hours) — last completed H1 close vs EMA20
        h1 = _resample(base, "1h")
        h1g = pd.DataFrame(
            {"h1g": np.where(h1["close"] > _ema(h1["close"], int(p["h1_ema"])), 1.0, -1.0)},
            index=h1.index,
        )
        out["h1g"] = _align_completed(h1g, pd.Timedelta(hours=1), out.index)["h1g"].fillna(0.0).values

        # D1 22:00 UTC session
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
        adxv = _adx(d1, int(p["regime_adx_period"]))
        reg = ((up | dn) & (adxv >= float(p["regime_adx_min"]))).astype(float)
        lag = int(p["regime_extra_lag_bars"])
        reg_lagged = reg.shift(lag) if lag else reg
        datr = _atr(d1, 14)
        hv = pd.DataFrame(
            {
                "ddir": np.where(up, 1.0, np.where(dn, -1.0, 0.0)),
                "reg2": reg_lagged.values,
                "datr": datr.values,
            },
            index=d1.index,
        )
        al = _align_completed(hv, pd.Timedelta(days=1), out.index)
        out["ddir"] = al["ddir"].fillna(0.0).values
        out["reg2"] = al["reg2"].fillna(0.0).values
        out["datr"] = al["datr"].values

        ix = out.index
        is_open = (ix.hour == 0) & (ix.minute == 0)
        op0 = pd.Series(np.where(is_open, out["open"].values, np.nan), index=ix).groupby(
            ix.floor("1D")
        ).transform("max")
        out["day_open"] = op0.values
        out["day_move"] = (out["close"] - out["day_open"]) / out["datr"]

        tod = ix.hour * 60 + ix.minute
        or_start = int(p["or_start_hour_utc"]) * 60 + int(p["or_start_minute_utc"])
        or_end = or_start + int(p["or_minutes"])
        in_or = (tod >= or_start) & (tod < or_end)
        in_trade = (tod >= or_end) & (tod < int(p["trade_end_hour_utc"]) * 60)
        dates = ix.date
        n = len(out)
        sig = np.zeros(n, dtype=int)
        stop = np.full(n, np.nan)
        orh = np.full(n, np.nan)
        orl = np.full(n, np.nan)
        close = out["close"].values
        high = out["high"].values
        low = out["low"].values
        atrv = out["atr"].values
        h1g_v = out["h1g"].values
        ddir_v = out["ddir"].values
        reg_v = out["reg2"].values
        dmv = out["day_move"].values
        smax = float(p["stop_max_atr"])
        minr = float(p["min_risk_price"])
        cap = int(p["max_signals_per_day"])
        mv_min = float(p["day_move_atr"])
        use_reg = bool(p["use_regime_filter"])
        require_ddir = bool(p["require_ddir"])

        cur_day = None
        day_hi = np.nan
        day_lo = np.nan
        used = 0
        for i in range(n):
            d = dates[i]
            if d != cur_day:
                cur_day, day_hi, day_lo, used = d, np.nan, np.nan, 0
            if in_or[i]:
                day_hi = high[i] if np.isnan(day_hi) else max(day_hi, high[i])
                day_lo = low[i] if np.isnan(day_lo) else min(day_lo, low[i])
                continue
            if not in_trade[i] or np.isnan(day_hi) or np.isnan(day_lo):
                continue
            orh[i], orl[i] = day_hi, day_lo
            if used >= cap:
                continue
            a = atrv[i]
            if np.isnan(a) or a <= 0:
                continue
            rng = day_hi - day_lo
            if rng < p["range_min_atr"] * a or rng > p["range_max_atr"] * a:
                continue
            if use_reg and not (reg_v[i] > 0.5):
                continue
            c = close[i]
            # Research order: orb2 (range + regime + H1 + close beyond OR) consumes
            # the day via cap_per_day; THEN spec_C drops the signal if ddir or the
            # day-move filter fails. A rejected first break still blocks later ones.
            if c > day_hi and h1g_v[i] > 0:
                st = max(day_lo, c - smax * a)
                if c - st > minr:
                    used += 1
                    ddir_ok = (not require_ddir) or (ddir_v[i] > 0)
                    move_ok = np.isfinite(dmv[i]) and dmv[i] >= mv_min
                    if ddir_ok and move_ok:
                        sig[i], stop[i] = 1, st
            elif c < day_lo and h1g_v[i] < 0:
                st = min(day_hi, c + smax * a)
                if st - c > minr:
                    used += 1
                    ddir_ok = (not require_ddir) or (ddir_v[i] < 0)
                    move_ok = np.isfinite(dmv[i]) and dmv[i] <= -mv_min
                    if ddir_ok and move_ok:
                        sig[i], stop[i] = -1, st

        # Research cal_filter: drop trades whose UTC entry_time date is an NFP day.
        nfp_hit = np.zeros(n, dtype=bool)
        if bool(p.get("skip_nfp", True)):
            nxt = pd.Series(out.index, index=out.index).shift(-1)
            fallback = pd.Series(out.index + pd.Timedelta(minutes=15), index=out.index)
            fill = pd.DatetimeIndex(nxt.where(nxt.notna(), fallback))
            nfp_hit = nfp_mask(fill).to_numpy()
            sig = np.where(nfp_hit, 0, sig)
            stop = np.where(nfp_hit, np.nan, stop)

        out["nfp_day"] = nfp_hit
        out["in_trade_window"] = in_trade
        out["or_high"] = orh
        out["or_low"] = orl
        out["signal"] = sig
        out["signal_stop"] = stop
        risk_abs = (out["close"] - out["signal_stop"]).abs()
        out["signal_target"] = out["close"] + np.sign(sig) * float(p["rr"]) * risk_abs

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
        mh = int(p["max_hold_bars"])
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
            score_components={"gold_ny_trendday_orb_trail_rules": 50.0},
            checks=checks,
            analysis=analysis,
            params={},
            params_version=self.version,
            extra={
                "management_plan": "GOLD_TDT_LOCKED",
                "be_trigger_r": 0.0,
                "trail_start_r": float(p["trail_start_r"]),
                "trail_dist_r": float(p["trail_dist_r"]),
                "max_hold_bars": mh,
                "max_hold_minutes": mh * 15,
                "no_fixed_tp": False,
                "max_open_positions": int(p["max_open_positions"]),
                "max_spread_usd": float(p["max_spread_usd"]),
                "or_high": float(state["or_high"].iloc[i]),
                "or_low": float(state["or_low"].iloc[i]),
                "day_open": float(state["day_open"].iloc[i]),
                "day_move": float(state["day_move"].iloc[i]),
                "ddir": float(state["ddir"].iloc[i]),
                "h1g": float(state["h1g"].iloc[i]),
                "candle_time_utc": str(state["time_utc"].iloc[i]),
                "skip_nfp": bool(p.get("skip_nfp", True)),
                "backtest_fill": "next_bar_open",
            },
            metadata={
                "source": (
                    "owner spec 2026-11-02 template; research round11 GOLD_NY_TRENDDAY_ORB_TRAIL_NONFP "
                    "exact: mv=0.5 rr=3.0 regime=reg2 no BE trail 1.5/1.0 hold=6h skip_nfp=True"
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
        return [entry + sign * risk * float(p["rr"])]

    def explain_signal(self, state, i, direction, params, extra):
        p = {**self.base_params, **(params or {})}
        buy = direction == "BUY"
        g = lambda k: state[k].iloc[i]
        a = g("atr")
        rng = g("or_high") - g("or_low")
        checks = [
            {
                "label": "Breakout window 14:00-16:00 UTC",
                "ok": bool(g("in_trade_window")),
                "detail": f"bar {g('time_utc')}",
            },
            {
                "label": "D1 regime trending (SMA50/200 + ADX>=20, two bars back)",
                "ok": bool(g("reg2") > 0.5),
                "detail": f"reg2={g('reg2')}",
            },
            {
                "label": "D1 trend agrees (last completed D1)",
                "ok": bool(g("ddir") > 0) if buy else bool(g("ddir") < 0),
                "detail": f"ddir={int(g('ddir'))}",
            },
            {
                "label": f"Day move ≥{p['day_move_atr']}×D1 ATR from 00:00 UTC open",
                "ok": bool(g("day_move") >= p["day_move_atr"]) if buy else bool(g("day_move") <= -p["day_move_atr"]),
                "detail": f"day_move={g('day_move'):.3f} open={g('day_open'):.2f}",
            },
            {
                "label": f"OR height {p['range_min_atr']}-{p['range_max_atr']} ATR",
                "ok": bool(p["range_min_atr"] * a <= rng <= p["range_max_atr"] * a) if np.isfinite(a) else False,
                "detail": f"range={rng:.2f} atr={a:.2f}",
            },
            {
                "label": "Close beyond opening range",
                "ok": bool(g("close") > g("or_high")) if buy else bool(g("close") < g("or_low")),
                "detail": f"close={g('close'):.2f} OR=[{g('or_low'):.2f}, {g('or_high'):.2f}]",
            },
            {
                "label": "H1 close vs EMA20 agrees",
                "ok": bool(g("h1g") > 0) if buy else bool(g("h1g") < 0),
                "detail": f"h1g={int(g('h1g'))}",
            },
            {
                "label": (
                    f"TP {p['rr']}R; no BE; trail {p['trail_dist_r']}R after "
                    f"+{p['trail_start_r']}R; max hold {p['max_hold_bars']} bars"
                ),
                "ok": True,
                "detail": "engine plan GOLD_TDT_LOCKED",
            },
            {
                "label": "NFP-day skip" if p.get("skip_nfp", True) else "NFP-day skip disabled",
                "ok": (not bool(p.get("skip_nfp", True))) or (not bool(g("nfp_day"))),
                "detail": f"skip_nfp={bool(p.get('skip_nfp', True))}",
            },
        ]
        analysis = (
            f"{direction} gold NY trend-day ORB: 15M close broke the 13:30–14:00 UTC range "
            f"with H1 EMA20, D1 regime (two bars back) and last D1 trend agreeing, day already "
            f"moved ≥{p['day_move_atr']}×D1 ATR from 00:00. Stop at the opposite range edge "
            f"capped at {p['stop_max_atr']} ATR, target {p['rr']}R. No BE — at "
            f"+{p['trail_start_r']}R trail {p['trail_dist_r']}R behind best; close after "
            f"{p['max_hold_bars']} bars if neither is hit. 1 trade/day. NFP days skipped by default."
        )
        return checks, analysis

    def tp_rrs(self, params) -> List[float]:
        return [float({**self.base_params, **(params or {})}["rr"])]
