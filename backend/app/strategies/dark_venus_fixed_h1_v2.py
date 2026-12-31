"""
Dark Venus Fixed v1.0 — H1 Bollinger breakout, XAUUSD / US100 / BTCUSD.
Source: round17_dark_venus/lock_and_test_oos.py (run_locked_fixed, apply_portfolio_rules),
round17_dark_venus/DarkVenusFixed.mq5.

Rules
-----
* H1 Bollinger Bands(20, 2.2, close), population std (ddof=0). Signal on the closed H1 bar.
* Breakout: BUY if close > upper band and previous completed D1 close > D1 SMA20;
            SELL if close < lower band and previous completed D1 close < D1 SMA20.
* Regime: H1 BB width ((upper-lower)/middle) > median of the last 100 H1 widths (incl. current).
* Entry: market at the next bar open.
* Entry-time filter (UTC, time of entry = signal bar close): hour < 21, and on Friday hour < 18.
* SL = 2.0 * H1 ATR14 (simple rolling mean of true range). TP = 2.5R.
* Backtest also skipped trades whose SL distance <= 2x the hour's round-trip cost (cost table not
  available to the engine; the spread cap plays a similar role).
* Max hold 16 h; forced close Friday 20:00 UTC. 1 trade per symbol at a time.
* Portfolio: max 2 open across the 3 markets; no new entries once realized loss of the UTC day <= -3R.

TRADE-MANAGER / RISK REQUIREMENTS: 16 h max hold, Friday 20:00 UTC flat, max 2 open across
XAUUSD+US100+BTCUSD for this strategy, -3R daily realized-loss cap.

Data: df = COMPLETED H1 bars indexed by bar OPEN time in UTC. Weekend bars (Sat, Sun before 21:00 UTC)
are ignored as in the backtest. M15 input is resampled to H1 internally.

V2 sizing (standalone module; entries and exits unchanged)
--------------------
Dark Venus Fixed v2 sizing: before each new entry, build the SHADOW equity curve of all closed Dark Venus Fixed trades (XAUUSD+US100+BTCUSD, in closing order) in FULL-SIZE R (trade result / size used). If that equity is below the average of its last 20 points, risk $7.50 (0.25x) on the new trade; otherwise $30. Fewer than 20 closed trades: $30. Entries, stops, targets, exits, -3R daily cap and max 2 open unchanged.
The risk engine must calculate the multiplier; the candidate default of 1.0 is only a placeholder.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

from .base import BaseStrategy, Candidate
from .equity_sizing_v2 import dv_v2_size  # noqa: F401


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
    return (idx.tz_localize("UTC") if idx.tz is None else idx.tz_convert("UTC")).as_unit("ns")


class DarkVenusFixedV2(BaseStrategy):
    id = "strategy_dark_venus_fixed_h1"
    name = "Dark Venus Fixed H1 BB Breakout (D1 SMA20, BB-width regime)"
    short_name = "DV-FIXED-H1"
    description = (
        "XAUUSD/US100/BTCUSD H1: buy when the H1 close breaks above the upper Bollinger Band (20, 2.2) with the "
        "previous daily close above the daily SMA20; sell when it breaks below the lower band with the previous "
        "daily close below SMA20; only when BB width is above its 100-bar median. No entries from 21:00 UTC or "
        "Friday from 18:00 UTC. SL 2x H1 ATR14, TP 2.5R, max hold 16 h, forced close Friday 20:00 UTC. "
        "Max 1 per symbol, max 2 open across markets, stop new entries after -3R realized on the UTC day. "
        "TRADE MANAGER MUST apply the 16 h and Friday 20:00 UTC exits."
    )
    version = "1.0"
    markets = ["XAUUSD", "US100", "BTCUSD", "USDJPY"]
    timeframes = ["1H"]
    min_bars = 800   # BB-width median 100 + daily SMA20 warmup

    base_params: Dict[str, Any] = {
        "bb_period": 20,
        "bb_dev": 2.2,
        "bbw_median_lookback": 100,
        "d1_sma": 20,
        "atr_period": 14,
        "stop_atr": 2.0,
        "tp_r": 2.5,
        "max_hold_hours": 16,
        "entry_end_hour_utc": 21,
        "friday_last_entry_hour_utc": 18,
        "friday_close_hour_utc": 20,
        "max_open_portfolio": 2,
        "daily_loss_cap_r": 3.0,
    }
    experiment_variables: Dict[str, Any] = {
        "bb_dev": {"type": "float", "min": 1.8, "max": 2.8},
        "bbw_median_lookback": {"type": "int", "min": 50, "max": 200},
        "stop_atr": {"type": "float", "min": 1.0, "max": 3.5},
        "tp_r": {"type": "float", "min": 1.5, "max": 4.0},
        "max_hold_hours": {"type": "int", "min": 6, "max": 48},
    }

    def compute(self, df: pd.DataFrame, params: Dict[str, Any]) -> Dict[str, Any]:
        idx = _utc_index(df)
        x = pd.DataFrame({k: df[k].to_numpy(float) for k in ("open", "high", "low", "close")}, index=idx)
        step = float(np.median(np.diff(idx.asi8) / 60e9)) if len(idx) > 2 else 60.0
        if step < 45:
            x = x.resample("60min").agg({"open": "first", "high": "max", "low": "min", "close": "last"}).dropna()
        # weekend filter as in load_m1: keep Mon-Fri and Sunday >= 21:00 UTC
        wd = x.index.day_of_week
        keep = (wd < 5) | ((wd == 6) & (x.index.hour >= 21))
        x = x[keep]
        h1 = x.resample("60min").agg({"open": "first", "high": "max", "low": "min", "close": "last"}).dropna()

        p = int(params["bb_period"])
        h1["sma"] = h1["close"].rolling(p).mean()
        h1["std"] = h1["close"].rolling(p).std(ddof=0)
        h1["upper"] = h1["sma"] + float(params["bb_dev"]) * h1["std"]
        h1["lower"] = h1["sma"] - float(params["bb_dev"]) * h1["std"]
        h1["bbw"] = (h1["upper"] - h1["lower"]) / h1["sma"]
        h1["bbw_med"] = h1["bbw"].rolling(int(params["bbw_median_lookback"])).median()
        pc = h1["close"].shift(1)
        tr = pd.concat([h1["high"] - h1["low"], (h1["high"] - pc).abs(), (h1["low"] - pc).abs()], axis=1).max(axis=1)
        h1["atr"] = tr.rolling(int(params["atr_period"])).mean()

        daily = x.resample("1D").agg({"open": "first", "high": "max", "low": "min", "close": "last"}).dropna()
        daily["sma20"] = daily["close"].rolling(int(params["d1_sma"])).mean()
        daily["tup20"] = (daily["close"] > daily["sma20"]).shift(1)
        h1["tup20"] = daily["tup20"].reindex(h1.index.floor("1D")).ffill().to_numpy()

        rl = (h1["close"] > h1["upper"]) & (h1["tup20"] == True) & (h1["bbw"] > h1["bbw_med"])  # noqa: E712
        rs = (h1["close"] < h1["lower"]) & (h1["tup20"] == False) & (h1["tup20"].notna()) & (h1["bbw"] > h1["bbw_med"])  # noqa: E712
        # NOTE: original uses (tup20 == False); NaN == False is False, same as here.
        atr_arr = h1["atr"].to_numpy()
        valid = np.isfinite(atr_arr) & (atr_arr > 0)
        sdir = np.where(valid & rl.to_numpy(), 1, np.where(valid & rs.to_numpy(), -1, 0))

        # entry time = H1 close; filter hour < 21 and Friday hour < 18
        close_t = h1.index + pd.Timedelta(hours=1)
        eh = close_t.hour.to_numpy(); ed = close_t.day_of_week.to_numpy()
        time_ok = ~((eh >= int(params["entry_end_hour_utc"])) |
                    ((ed == 4) & (eh >= int(params["friday_last_entry_hour_utc"]))))
        sdir = np.where(time_ok, sdir, 0)

        # map to df rows: signal on the last df bar of each H1 bucket
        if step < 45:
            key = idx.floor("1h")
        else:
            key = idx
        pos = h1.index.get_indexer(key)
        is_last = np.r_[key[1:] != key[:-1], True]
        # the final row of df: if df is H1 it is closed; if M15, only if it ends the hour
        if step < 45:
            is_last[-1] = (idx[-1].minute + int(round(step))) >= 60
        pos_eff = np.where(is_last, pos, -1)
        n = len(df)
        out = {k: np.full(n, np.nan) for k in ("upper", "lower", "mid", "bbw", "bbw_med", "atr", "h1close")}
        od = np.zeros(n, dtype=int)
        tup = np.full(n, np.nan)
        ok = pos_eff >= 0
        pe = pos_eff[ok]
        od[ok] = sdir[pe]
        out["upper"][ok] = h1["upper"].to_numpy()[pe]
        out["lower"][ok] = h1["lower"].to_numpy()[pe]
        out["mid"][ok] = h1["sma"].to_numpy()[pe]
        out["bbw"][ok] = h1["bbw"].to_numpy()[pe]
        out["bbw_med"][ok] = h1["bbw_med"].to_numpy()[pe]
        out["atr"][ok] = atr_arr[pe]
        out["h1close"][ok] = h1["close"].to_numpy()[pe]
        tv = h1["tup20"].to_numpy()
        tup[ok] = [float(v) if v is not None and not pd.isna(v) else np.nan for v in tv[pe]]
        return {"sig": od, "tup20": tup, "index": idx, "step": step, **out}

    def detect_on_bar(self, state: Dict[str, Any], i: int) -> Optional[Dict[str, Any]]:
        s = int(state["sig"][i])
        if s == 0:
            return None
        return {"direction": "BUY" if s == 1 else "SELL", "i": i}

    def calculate_risk(self, df, state, i, direction, params) -> Dict[str, float]:
        d = 1 if direction == "BUY" else -1
        entry = float(state["h1close"][i])    # estimate; backtest fills at next M1 open
        dist = float(params["stop_atr"]) * float(state["atr"][i])
        return {"entry": entry, "sl": entry - d * dist, "risk": dist}

    def calculate_targets(self, entry: float, risk: float, direction: str,
                          params: Dict[str, Any]) -> List[float]:
        s = 1.0 if direction == "BUY" else -1.0
        return [entry + s * risk * float(params["tp_r"])]

    def _build_base_candidate(self, state, i, event, df, market, timeframe, params,
                        higher_frames, score_context) -> Optional[Candidate]:
        direction = event["direction"]
        rk = self.calculate_risk(df, state, i, direction, params)
        if rk["risk"] <= 0 or np.isnan(rk["risk"]):
            return None
        tps = self.calculate_targets(rk["entry"], rk["risk"], direction, params)
        checks, analysis = self.explain_signal(state, i, direction, params, {})
        step = state["step"]
        bar_close = state["index"][i] + pd.Timedelta(minutes=step if step < 45 else 60)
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
            score=58,
            score_components={"bb_breakout": 38.0, "d1_trend": 20.0},
            checks=checks,
            analysis=analysis,
            params={},
            params_version=self.version,
            extra={},
            metadata={
                "source": "Round 17 Dark Venus Fixed v1.0 (locked)",
                "order_type": "MARKET",
                "entry_note": "market at next open; entry/SL/TP shown from the signal close. SL/TP are 2 ATR / 2.5R from the actual fill",
                "signal_close_utc": str(bar_close),
                "trade_management": {
                    "time_exit": "close after 16 h in trade",
                    "friday_exit": "close Friday 20:00 UTC",
                    "max_open_per_symbol": 1,
                    "max_open_portfolio": int(params["max_open_portfolio"]),
                    "daily_loss_cap_r": float(params["daily_loss_cap_r"]),
                },
                "risk_usd_default": 30,
            },
        )

    def explain_signal(self, state, i, direction, params, extra):
        d = 1 if direction == "BUY" else -1
        c = float(state["h1close"][i])
        band = float(state["upper"][i]) if d == 1 else float(state["lower"][i])
        checks = [
            {"label": f"H1 close {'above upper' if d == 1 else 'below lower'} BB(20, 2.2)",
             "ok": (c > band) if d == 1 else (c < band), "detail": f"close={c:.5g} band={band:.5g}"},
            {"label": "Previous D1 close vs D1 SMA20 aligned", "ok": True,
             "detail": f"prev D1 above SMA20={bool(state['tup20'][i] == 1.0)}"},
            {"label": "BB width above 100-bar median", "ok": bool(state["bbw"][i] > state["bbw_med"][i]),
             "detail": f"width={state['bbw'][i]:.5f} median={state['bbw_med'][i]:.5f}"},
        ]
        analysis = (f"{direction} H1 BB breakout with daily SMA20 trend and expanding BB width. "
                    f"SL 2x ATR14, TP 2.5R, max hold 16 h, Friday 20:00 UTC close.")
        return checks, analysis

    def tp_rrs(self, params) -> List[float]:
        return [float(params["tp_r"])]

    # V2 identity and sizing
    id = 'strategy_dark_venus_fixed_h1_v2'
    name = 'Dark Venus Fixed H1 BB Breakout (D1 SMA20, BB-width regime) v2 (drawdown sizing)'
    short_name = 'DV-FIXED-H1-V2'
    description = 'XAUUSD/US100/BTCUSD H1: buy when the H1 close breaks above the upper Bollinger Band (20, 2.2) with the previous daily close above the daily SMA20; sell when it breaks below the lower band with the previous daily close below SMA20; only when BB width is above its 100-bar median. No entries from 21:00 UTC or Friday from 18:00 UTC. SL 2x H1 ATR14, TP 2.5R, max hold 16 h, forced close Friday 20:00 UTC. Max 1 per symbol, max 2 open across markets, stop new entries after -3R realized on the UTC day. TRADE MANAGER MUST apply the 16 h and Friday 20:00 UTC exits. V2: Dark Venus Fixed v2 sizing: before each new entry, build the SHADOW equity curve of all closed Dark Venus Fixed trades (XAUUSD+US100+BTCUSD, in closing order) in FULL-SIZE R (trade result / size used). If that equity is below the average of its last 20 points, risk $7.50 (0.25x) on the new trade; otherwise $30. Fewer than 20 closed trades: $30. Entries, stops, targets, exits, -3R daily cap and max 2 open unchanged.'
    version = '2.0'
    base_params = {'bb_period': 20, 'bb_dev': 2.2, 'bbw_median_lookback': 100, 'd1_sma': 20, 'atr_period': 14, 'stop_atr': 2.0, 'tp_r': 2.5, 'max_hold_hours': 16, 'entry_end_hour_utc': 21, 'friday_last_entry_hour_utc': 18, 'friday_close_hour_utc': 20, 'max_open_portfolio': 2, 'daily_loss_cap_r': 3.0, 'ec_sizing_curve': 'shadow', 'ec_sizing_lookback': 20, 'ec_sizing_reduced_mult': 0.25, 'base_risk_usd': 30}

    def build_candidate(self, state, i, event, df, market, timeframe, params,
                        higher_frames, score_context) -> Optional[Candidate]:
        cand = self._build_base_candidate(state, i, event, df, market, timeframe, params,
                                       higher_frames, score_context)
        if cand is None:
            return None
        md = dict(cand.metadata or {})
        md["source"] = str(md.get("source", "")) + " + Round 19 drawdown sizing"
        md["risk_sizing"] = {
            "curve": "shadow",
            "lookback_closed_trades": 20,
            "reduced_multiplier": 0.25,
            "rule": 'Dark Venus Fixed v2 sizing: before each new entry, build the SHADOW equity curve of all closed Dark Venus Fixed trades (XAUUSD+US100+BTCUSD, in closing order) in FULL-SIZE R (trade result / size used). If that equity is below the average of its last 20 points, risk $7.50 (0.25x) on the new trade; otherwise $30. Fewer than 20 closed trades: $30. Entries, stops, targets, exits, -3R daily cap and max 2 open unchanged.',
            "helper": "equity_sizing_v2.dv_v2_size",
        }
        # Default 1.0: the risk engine replaces this with dv_v2_size(closed trade history).
        md["risk_size_multiplier"] = 1.0
        md["risk_usd_default"] = 30
        cand.metadata = md
        return cand
