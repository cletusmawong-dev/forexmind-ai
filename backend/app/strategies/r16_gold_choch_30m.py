"""
R16 — XAUUSD 30m Structure-Break (CHoCH / BOS), filtered version FLT_RET_D1_CORE.

Source of truth: round16_choch_30m/run_oos_2026.py + LOCKED_RULES.md (locked before 2026 OOS).

Rules
-----
* Structure (non-repainting, L=5, R=5): bar k = t-5 is a swing high confirmed at the close of
  bar t if high[k] > max(high[k-5..k-1]) and high[k] >= max(high[k+1..k+5]); swing low if
  low[k] < min(low[k-5..k-1]) and low[k] <= min(low[k+1..k+5]).
* Bullish break: close[t] > last swing high (not yet broken) -> CHoCH if trend was -1, BOS if +1.
  Bearish break: close[t] < last swing low -> CHoCH if trend was +1, BOS if -1.
* Filter: longs only if previous completed D1 close > D1 EMA50; shorts only if below.
* Session: the 30m signal bar must CLOSE between 07:00 and 17:30 UTC (code rule
  7 <= hour(bar_end) <= 17).
* Entry: RETEST LIMIT at the broken swing level, valid 180 minutes; cancelled if SL is
  touched before the fill or if unfilled after 3 h.
* SL: opposite confirmed swing -/+ 0.25*ATR14(30m), distance clamped to [1.0, 3.5]*ATR14
  from the limit price. Skip if filled risk <= 0.5.
* TP1 +1R (close 1/3, SL -> BE), TP2 +2R (close 1/3), TP3 +3R (close last 1/3).
* Time exits: 48 h after entry, or Friday 20:00 UTC. Max 1 open position.

TRADE-MANAGER REQUIREMENTS: limit order at entry (cancel after 180 min / if SL touched first),
partial closes 1/3 at TP1 and TP2 with SL to breakeven after TP1, time exit after 48 h and
Friday 20:00 UTC flat, max 1 open XAUUSD position for this strategy.

Data assumptions: df holds COMPLETED 30m bars indexed by bar OPEN time in UTC (tz-aware or
naive-UTC). Zero-range bars (high == low, closed market) are ignored exactly as in the
backtest. D1 bars are UTC-midnight days built from the 30m bars.
"""
from __future__ import annotations

import math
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
    if idx.tz is None:
        idx = idx.tz_localize("UTC")
    else:
        idx = idx.tz_convert("UTC")
    return pd.DatetimeIndex(idx).as_unit("ns")


class GoldCHoCH30m(BaseStrategy):
    # ---------------- IDENTITY ----------------
    id = "strategy_r16_gold_choch_30m"
    name = "R16 Gold 30m CHoCH/BOS Retest (D1 EMA50, 07-17 UTC)"
    short_name = "R16-CHOCH30"
    description = (
        "XAUUSD 30m: major CHoCH or BOS (5/5 confirmed swings, non-repainting) in the direction of "
        "the previous daily close vs D1 EMA50, signal bar closing 07:00-17:30 UTC. Retest LIMIT order "
        "at the broken swing level, valid 3 h (cancel if SL touched first). SL = opposite swing "
        "-/+0.25 ATR14, clamped to 1.0-3.5 ATR from the limit. TP1 +1R close 1/3 and SL to breakeven, "
        "TP2 +2R close 1/3, TP3 +3R close rest. Exit after 48 h or Friday 20:00 UTC. Max 1 open. "
        "TRADE MANAGER MUST: place the limit order, manage partials/BE, apply the 48 h and Friday exits."
    )
    version = "1.0"
    markets = ["XAUUSD"]
    timeframes = ["30M"]
    min_bars = 2500   # ~52 trading days of 30m bars: D1 EMA50 needs ~50 daily bars to settle

    base_params: Dict[str, Any] = {
        "pivot_left": 5,
        "pivot_right": 5,
        "atr_period": 14,
        "d1_ema": 50,
        "session_start_close_hour_utc": 7,
        "session_end_close_hour_utc": 17,   # hour of bar close; 17 allows closes 17:00 and 17:30
        "sl_buffer_atr": 0.25,
        "sl_min_atr": 1.0,
        "sl_max_atr": 3.5,
        "min_risk_price": 0.5,
        "tp1_r": 1.0,
        "tp2_r": 2.0,
        "tp3_r": 3.0,
        "limit_valid_minutes": 180,
        "max_hold_hours": 48,
        "friday_close_hour_utc": 20,
    }
    experiment_variables: Dict[str, Any] = {
        "pivot_left": {"type": "int", "min": 3, "max": 10},
        "pivot_right": {"type": "int", "min": 3, "max": 10},
        "d1_ema": {"type": "int", "min": 20, "max": 200},
        "sl_buffer_atr": {"type": "float", "min": 0.0, "max": 1.0},
        "sl_min_atr": {"type": "float", "min": 0.5, "max": 2.0},
        "sl_max_atr": {"type": "float", "min": 2.0, "max": 5.0},
    }

    # ---------------- (1) INDICATORS ----------------
    def compute(self, df: pd.DataFrame, params: Dict[str, Any]) -> Dict[str, Any]:
        idx = _utc_index(df)
        o = df["open"].to_numpy(float)
        h = df["high"].to_numpy(float)
        l = df["low"].to_numpy(float)
        c = df["close"].to_numpy(float)
        n = len(df)
        active = h > l                      # zero-range closed-market bars excluded
        act = np.flatnonzero(active)
        L = int(params["pivot_left"])
        R = int(params["pivot_right"])

        ev_dir = np.zeros(n, dtype=int)
        ev_type = np.array([""] * n, dtype=object)
        broken = np.full(n, np.nan)
        opp = np.full(n, np.nan)

        H = h[act]; Lo = l[act]; C = c[act]
        N = len(act)
        last_sh = np.nan; last_sl = np.nan
        sh_broken = True; sl_broken = True
        trend = 0
        for t in range(L + R, N):
            k = t - R
            hk = H[k]
            is_ph = True
            for j in range(k - L, k):
                if H[j] >= hk:
                    is_ph = False
                    break
            if is_ph:
                for j in range(k + 1, k + R + 1):
                    if H[j] > hk:
                        is_ph = False
                        break
            if is_ph:
                last_sh = hk
                sh_broken = False
            lk = Lo[k]
            is_pl = True
            for j in range(k - L, k):
                if Lo[j] <= lk:
                    is_pl = False
                    break
            if is_pl:
                for j in range(k + 1, k + R + 1):
                    if Lo[j] < lk:
                        is_pl = False
                        break
            if is_pl:
                last_sl = lk
                sl_broken = False

            ct = C[t]
            bull = (not sh_broken) and (not math.isnan(last_sh)) and (ct > last_sh)
            bear = (not sl_broken) and (not math.isnan(last_sl)) and (ct < last_sl)
            gi = act[t]
            if bull and not bear:
                sh_broken = True
                et = "CHOCH" if trend == -1 else ("BOS" if trend == 1 else "INIT")
                trend = 1
                if et in ("CHOCH", "BOS") and not math.isnan(last_sl):
                    ev_dir[gi] = 1; ev_type[gi] = et; broken[gi] = last_sh; opp[gi] = last_sl
            elif bear and not bull:
                sl_broken = True
                et = "CHOCH" if trend == 1 else ("BOS" if trend == -1 else "INIT")
                trend = -1
                if et in ("CHOCH", "BOS") and not math.isnan(last_sh):
                    ev_dir[gi] = -1; ev_type[gi] = et; broken[gi] = last_sl; opp[gi] = last_sh

        # ATR14 on active 30m bars (Wilder, ewm alpha=1/14, adjust=False)
        p = int(params["atr_period"])
        hs = pd.Series(H); ls = pd.Series(Lo); cs = pd.Series(C)
        pc = cs.shift(1)
        tr = pd.concat([hs - ls, (hs - pc).abs(), (ls - pc).abs()], axis=1).max(axis=1)
        atr_act = tr.ewm(alpha=1 / p, adjust=False).mean().to_numpy()
        atr = np.full(n, np.nan)
        atr[act] = atr_act

        # D1 trend: previous COMPLETED UTC day close vs D1 EMA
        bar_end = idx + pd.Timedelta(minutes=30)
        a_idx = idx[act]
        d1 = pd.DataFrame({"high": H, "low": Lo, "close": C}, index=a_idx).resample("1D").agg(
            {"high": "max", "low": "min", "close": "last"}).dropna()
        d1 = d1[d1["high"] > d1["low"]]
        d1_ema = d1["close"].ewm(span=int(params["d1_ema"]), adjust=False).mean()
        d1_av = pd.DataFrame({
            "avail": (d1.index + pd.Timedelta(days=1)).as_unit("ns"),
            "d1_close": d1["close"].to_numpy(),
            "d1_ema": d1_ema.to_numpy(),
        })
        left = pd.DataFrame({"bar_end": bar_end.as_unit("ns"), "pos": np.arange(n)}).sort_values("bar_end")
        m = pd.merge_asof(left, d1_av.sort_values("avail"), left_on="bar_end", right_on="avail",
                          direction="backward").sort_values("pos")
        d1c = m["d1_close"].to_numpy()
        d1e = m["d1_ema"].to_numpy()

        close_hour = bar_end.hour.to_numpy()
        return {
            "df_index": idx,
            "active": active,
            "ev_dir": ev_dir,
            "ev_type": ev_type,
            "broken": broken,
            "opp": opp,
            "atr": atr,
            "d1_close": d1c,
            "d1_ema": d1e,
            "close_hour": close_hour,
            "close": c,
        }

    # ---------------- (2) ENTRY RULE ----------------
    def detect_on_bar(self, state: Dict[str, Any], i: int) -> Optional[Dict[str, Any]]:
        d = int(state["ev_dir"][i])
        if d == 0 or not state["active"][i]:
            return None
        atr = state["atr"][i]
        if math.isnan(atr) or atr <= 0:
            return None
        p = self.base_params
        hr = int(state["close_hour"][i])
        if not (int(p["session_start_close_hour_utc"]) <= hr <= int(p["session_end_close_hour_utc"])):
            return None
        dc, de = state["d1_close"][i], state["d1_ema"][i]
        if np.isnan(dc) or np.isnan(de):
            return None
        if d == 1 and not (dc > de):
            return None
        if d == -1 and not (dc < de):
            return None
        return {"direction": "BUY" if d == 1 else "SELL", "i": i, "signal_type": str(state["ev_type"][i])}

    # ---------------- (3) ASSEMBLE ----------------
    def build_candidate(self, state, i, event, df, market, timeframe, params,
                        higher_frames, score_context) -> Optional[Candidate]:
        direction = event["direction"]
        rk = self.calculate_risk(df, state, i, direction, params)
        if rk["risk"] <= float(params["min_risk_price"]):
            return None
        tps = self.calculate_targets(rk["entry"], rk["risk"], direction, params)
        checks, analysis = self.explain_signal(state, i, direction, params, event)
        bar_open = state["df_index"][i]
        bar_close = bar_open + pd.Timedelta(minutes=30)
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
            score=60,
            score_components={"structure_break": 40.0, "d1_trend": 20.0},
            checks=checks,
            analysis=analysis,
            params={},
            params_version=self.version,
            extra={},
            metadata={
                "source": "Round 16 FLT_RET_D1_CORE (locked)",
                "signal_type": event.get("signal_type"),
                "order_type": "LIMIT",
                "limit_price": rk["entry"],
                "limit_valid_from_utc": str(bar_close),
                "limit_expires_utc": str(bar_close + pd.Timedelta(minutes=int(params["limit_valid_minutes"]))),
                "cancel_if_sl_touched_before_fill": True,
                "trade_management": {
                    "tp1": "close 1/3 at TP1 (+1R), move SL to breakeven (entry)",
                    "tp2": "close 1/3 at TP2 (+2R)",
                    "tp3": "close final 1/3 at TP3 (+3R)",
                    "time_exit": "close after 48 h in trade",
                    "friday_exit": "close at Friday 20:00 UTC",
                    "max_open_positions": 1,
                },
                "risk_usd_default": 30,
            },
        )

    # ---------------- (4) STOP ----------------
    def calculate_risk(self, df, state, i, direction, params) -> Dict[str, float]:
        d = 1 if direction == "BUY" else -1
        entry = float(state["broken"][i])          # retest limit at the broken swing level
        atr = float(state["atr"][i])
        raw_sl = float(state["opp"][i]) - d * float(params["sl_buffer_atr"]) * atr
        dist = d * (entry - raw_sl)
        dist = min(max(dist, float(params["sl_min_atr"]) * atr), float(params["sl_max_atr"]) * atr)
        sl = entry - d * dist
        return {"entry": entry, "sl": sl, "risk": abs(entry - sl)}

    # ---------------- (5) TARGETS ----------------
    def calculate_targets(self, entry: float, risk: float, direction: str,
                          params: Dict[str, Any]) -> List[float]:
        s = 1.0 if direction == "BUY" else -1.0
        return [entry + s * risk * float(params["tp1_r"]),
                entry + s * risk * float(params["tp2_r"]),
                entry + s * risk * float(params["tp3_r"])]

    # ---------------- (6) REASONING ----------------
    def explain_signal(self, state, i, direction, params, extra):
        d = 1 if direction == "BUY" else -1
        dc, de = float(state["d1_close"][i]), float(state["d1_ema"][i])
        hr = int(state["close_hour"][i])
        st = extra.get("signal_type", "") if isinstance(extra, dict) else ""
        checks = [
            {"label": f"Major {st or 'CHoCH/BOS'} {'bullish' if d == 1 else 'bearish'} break",
             "ok": True,
             "detail": f"close={state['close'][i]:.3f} broke swing {state['broken'][i]:.3f}"},
            {"label": "Previous D1 close vs D1 EMA50 aligned",
             "ok": bool((dc > de) if d == 1 else (dc < de)),
             "detail": f"D1 close={dc:.3f} EMA50={de:.3f}"},
            {"label": "Signal bar close in 07:00-17:30 UTC",
             "ok": bool(7 <= hr <= 17), "detail": f"close hour={hr:02d} UTC"},
        ]
        analysis = (f"{direction} {st}: 30m close broke the swing at {state['broken'][i]:.3f} with the D1 EMA50 trend. "
                    f"Retest limit at {state['broken'][i]:.3f} (valid 3 h), SL beyond opposite swing "
                    f"{state['opp'][i]:.3f}, TP1/TP2/TP3 at 1R/2R/3R.")
        return checks, analysis

    # ---------------- (7) BACKTEST SUPPORT ----------------
    def tp_rrs(self, params) -> List[float]:
        return [float(params["tp1_r"]), float(params["tp2_r"]), float(params["tp3_r"])]
