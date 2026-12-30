"""
R3 Engine 2 — Daily Connors RSI(2) dip-buy (D1-RSI2), long only, XAUUSD / US100 / BTCUSD.
Source: round3/run_forward_2026_r3.py (run_engine2_d1), round3/engine_r3.py (simulate_trades),
round3/LOCKED_RULES_ROUND3.md. (US500 was in the original Engine 2; the locked no-US500 version uses
XAUUSD, US100, BTCUSD.)

Rules
-----
* Daily candles, UTC days.
* Uptrend: D1 close > D1 EMA200.
* Trigger: D1 RSI(2) < 15 at the daily close (Wilder RSI) -> MARKET BUY at the next daily open.
* Catastrophe SL: 3.0 * D1 ATR14 below the entry.
* Exit: at the daily close when D1 close > D1 SMA5, or after 10 daily bars (entry bar counts as 1). No Friday rule.
* First 205 daily bars ignored (warmup).
* Portfolio max 2 open across R3 engines.

TRADE-MANAGER REQUIREMENTS: market entry at the daily open after the signal; exit at the daily close when
close > SMA5 or after 10 trading days. There is no fixed take profit, so tps=[] (exit is signal/time managed,
not a price target). If the engine rejects empty tps for non-trail strategies, the trade manager must be
allowed to accept this strategy's candidates explicitly (see IMPLEMENTATION_GUIDE.md).

Data: df = COMPLETED D1 bars indexed by day OPEN (UTC midnight). If H1/M15 bars are supplied they are
resampled to UTC days internally; the last day is dropped unless the data reaches that day's end.

V2 sizing (standalone module; entries and exits unchanged)
--------------------
R3 v2 sizing: before each new entry, build the ACTUAL equity curve of all closed R3 trades (both engines, XAUUSD+US100+BTCUSD, in closing order, in R where 1R = $30 base risk, after sizing). If that equity is below the average of its last 10 points, risk $7.50 (0.25x) on the new trade; otherwise $30. Fewer than 10 closed trades: $30. Entries, stops, targets and exits are unchanged.
The risk engine must calculate the multiplier; the candidate default of 1.0 is only a placeholder.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

from .base import BaseStrategy, Candidate
from .equity_sizing_v2 import r3_v2_size  # noqa: F401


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


def _atr(h, l, c, period):
    prev_c = np.roll(c, 1)
    prev_c[0] = c[0]
    tr = np.maximum(h - l, np.maximum(np.abs(h - prev_c), np.abs(l - prev_c)))
    return pd.Series(tr).ewm(alpha=1.0 / period, adjust=False).mean().to_numpy()


def _rsi(c, period):
    delta = np.diff(c, prepend=c[0])
    gain = np.where(delta > 0, delta, 0.0)
    loss = np.where(delta < 0, -delta, 0.0)
    ag = pd.Series(gain).ewm(alpha=1.0 / period, adjust=False).mean().to_numpy()
    al = pd.Series(loss).ewm(alpha=1.0 / period, adjust=False).mean().to_numpy()
    rs = np.divide(ag, al, out=np.full_like(ag, 100.0), where=al > 1e-12)
    return 100.0 - (100.0 / (1.0 + rs))


class R3Rsi2DailyV2(BaseStrategy):
    id = "strategy_r3_rsi2_daily"
    name = "R3 Daily RSI(2) Dip-Buy above D1 EMA200"
    short_name = "R3-RSI2-D1"
    description = (
        "XAUUSD/US100/BTCUSD daily, long only: when the daily close is above the D1 EMA200 and RSI(2) closes "
        "below 15, buy at the next daily open. Catastrophe stop 3x daily ATR14. Exit at the daily close when "
        "the close is above the daily SMA5, or after 10 trading days. No fixed take profit (tps=[]): exit is "
        "signal/time managed by the TRADE MANAGER, which must watch the daily close."
    )
    version = "1.0"
    markets = ["XAUUSD", "US100", "BTCUSD"]
    timeframes = ["1D"]
    min_bars = 260

    MIN_STOP_PCT = {"XAUUSD": 0.0015, "US100": 0.0015, "BTCUSD": 0.0040}

    base_params: Dict[str, Any] = {
        "ema_trend": 200,
        "rsi_period": 2,
        "rsi_entry_below": 15.0,
        "atr_period": 14,
        "stop_atr": 3.0,
        "exit_sma": 5,
        "max_hold_days": 10,
        "warmup_bars": 205,
    }
    experiment_variables: Dict[str, Any] = {
        "rsi_entry_below": {"type": "float", "min": 5.0, "max": 25.0},
        "stop_atr": {"type": "float", "min": 2.0, "max": 5.0},
        "exit_sma": {"type": "int", "min": 3, "max": 10},
        "max_hold_days": {"type": "int", "min": 5, "max": 20},
    }

    def compute(self, df: pd.DataFrame, params: Dict[str, Any]) -> Dict[str, Any]:
        idx = _utc_index(df)
        x = pd.DataFrame({k: df[k].to_numpy(float) for k in ("open", "high", "low", "close")}, index=idx)
        intraday = len(idx) > 2 and np.median(np.diff(idx.asi8) / 60e9) < 1200
        if intraday:
            last_seen = idx[-1] + pd.Timedelta(minutes=float(np.median(np.diff(idx.asi8) / 60e9)))
            x = x.resample("1D").agg({"open": "first", "high": "max", "low": "min", "close": "last"}).dropna(subset=["open"])
            # drop a still-forming last day
            if len(x) and x.index[-1] + pd.Timedelta(days=1) > last_seen:
                x = x.iloc[:-1]
        c = x["close"].to_numpy(); h = x["high"].to_numpy(); l = x["low"].to_numpy()
        n = len(x)
        a14 = _atr(h, l, c, int(params["atr_period"]))
        r2 = _rsi(c, int(params["rsi_period"]))
        sma5 = pd.Series(c).rolling(int(params["exit_sma"]), min_periods=int(params["exit_sma"])).mean().to_numpy()
        ema_t = pd.Series(c).ewm(span=int(params["ema_trend"]), adjust=False).mean().to_numpy()
        sig = np.where((c > ema_t) & (r2 < float(params["rsi_entry_below"])), 1, 0)
        sig[: int(params["warmup_bars"])] = 0

        out_sig = np.zeros(len(df), dtype=int)
        arrs = {k: np.full(len(df), np.nan) for k in ("atr", "rsi2", "sma5", "ema", "dclose")}
        exit_sig = np.zeros(len(df), dtype=bool)
        if not intraday and len(x) == len(df):
            pos = np.arange(n)
        else:
            # attach each daily value to the last df row belonging to that day
            day = idx.floor("1D")
            last_of_day = np.r_[day[1:] != day[:-1], True]
            pos = x.index.get_indexer(day)
            pos = np.where(last_of_day, pos, -1)
        ok = pos >= 0
        out_sig[ok] = sig[pos[ok]]
        arrs["atr"][ok] = a14[pos[ok]]
        arrs["rsi2"][ok] = r2[pos[ok]]
        arrs["sma5"][ok] = sma5[pos[ok]]
        arrs["ema"][ok] = ema_t[pos[ok]]
        arrs["dclose"][ok] = c[pos[ok]]
        exit_sig[ok] = (c > sma5)[pos[ok]]
        return {"sig": out_sig, "exit_close_above_sma": exit_sig, "close": df["close"].to_numpy(float),
                "index": idx, **arrs}

    def detect_on_bar(self, state: Dict[str, Any], i: int) -> Optional[Dict[str, Any]]:
        if int(state["sig"][i]) != 1 or np.isnan(state["atr"][i]) or state["atr"][i] <= 0:
            return None
        return {"direction": "BUY", "i": i}

    def calculate_risk(self, df, state, i, direction, params) -> Dict[str, float]:
        # entry estimate = signal daily close (backtest fills at next daily open)
        entry = float(state["dclose"][i])
        dist = float(params["stop_atr"]) * float(state["atr"][i])
        return {"entry": entry, "sl": entry - dist, "risk": dist}

    def calculate_targets(self, entry: float, risk: float, direction: str,
                          params: Dict[str, Any]) -> List[float]:
        return []   # no fixed TP: exit when D1 close > SMA5 or after 10 trading days

    def _build_base_candidate(self, state, i, event, df, market, timeframe, params,
                        higher_frames, score_context) -> Optional[Candidate]:
        direction = "BUY"
        rk = self.calculate_risk(df, state, i, direction, params)
        if rk["risk"] <= 0:
            return None
        if rk["risk"] < self.MIN_STOP_PCT.get(market, 0.0) * rk["entry"]:
            return None
        tps = self.calculate_targets(rk["entry"], rk["risk"], direction, params)
        checks, analysis = self.explain_signal(state, i, direction, params, {})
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
            score=55,
            score_components={"rsi2_dip": 35.0, "d1_trend": 20.0},
            checks=checks,
            analysis=analysis,
            params={},
            params_version=self.version,
            extra={},
            metadata={
                "source": "Round 3 Engine 2 D1-RSI2 (locked, no US500)",
                "order_type": "MARKET",
                "entry_note": "buy at the next daily open; entry/SL shown are based on the signal close and 3xATR; SL = fill - 3*ATR14",
                "trail_managed": False,
                "signal_managed": True,
                "required_exit": "TRADE MANAGER MUST close at the daily close when D1 close > D1 SMA5, or after 10 trading days",
                "exit_rule": {"close_above_sma": int(params["exit_sma"]), "max_hold_trading_days": int(params["max_hold_days"])},
                "portfolio_max_open_r3": 2,
                "risk_usd_default": 30,
            },
        )

    def explain_signal(self, state, i, direction, params, extra):
        c = float(state["dclose"][i]); e = float(state["ema"][i]); r = float(state["rsi2"][i])
        checks = [
            {"label": "D1 close above EMA200", "ok": c > e, "detail": f"close={c:.5g} EMA200={e:.5g}"},
            {"label": f"D1 RSI(2) < {params['rsi_entry_below']}", "ok": r < float(params["rsi_entry_below"]),
             "detail": f"RSI2={r:.2f}"},
        ]
        analysis = (f"BUY dip: daily RSI(2)={r:.1f} in a D1 uptrend (close above EMA200). Buy next daily open, "
                    f"catastrophe SL 3x daily ATR. Exit on daily close above SMA5 or after 10 trading days.")
        return checks, analysis

    def tp_rrs(self, params) -> List[float]:
        return []

    # V2 identity and sizing
    id = 'strategy_r3_rsi2_daily_v2'
    name = 'R3 Daily RSI(2) Dip-Buy above D1 EMA200 v2 (drawdown sizing)'
    short_name = 'R3-RSI2-D1-V2'
    description = 'XAUUSD/US100/BTCUSD daily, long only: when the daily close is above the D1 EMA200 and RSI(2) closes below 15, buy at the next daily open. Catastrophe stop 3x daily ATR14. Exit at the daily close when the close is above the daily SMA5, or after 10 trading days. No fixed take profit (tps=[]): exit is signal/time managed by the TRADE MANAGER, which must watch the daily close. V2: R3 v2 sizing: before each new entry, build the ACTUAL equity curve of all closed R3 trades (both engines, XAUUSD+US100+BTCUSD, in closing order, in R where 1R = $30 base risk, after sizing). If that equity is below the average of its last 10 points, risk $7.50 (0.25x) on the new trade; otherwise $30. Fewer than 10 closed trades: $30. Entries, stops, targets and exits are unchanged.'
    version = '2.0'
    base_params = {'ema_trend': 200, 'rsi_period': 2, 'rsi_entry_below': 15.0, 'atr_period': 14, 'stop_atr': 3.0, 'exit_sma': 5, 'max_hold_days': 10, 'warmup_bars': 205, 'ec_sizing_curve': 'actual', 'ec_sizing_lookback': 10, 'ec_sizing_reduced_mult': 0.25, 'base_risk_usd': 30}

    def build_candidate(self, state, i, event, df, market, timeframe, params,
                        higher_frames, score_context) -> Optional[Candidate]:
        cand = self._build_base_candidate(state, i, event, df, market, timeframe, params,
                                       higher_frames, score_context)
        if cand is None:
            return None
        md = dict(cand.metadata or {})
        md["source"] = str(md.get("source", "")) + " + Round 19 drawdown sizing"
        md["risk_sizing"] = {
            "curve": "actual",
            "lookback_closed_trades": 10,
            "reduced_multiplier": 0.25,
            "rule": 'R3 v2 sizing: before each new entry, build the ACTUAL equity curve of all closed R3 trades (both engines, XAUUSD+US100+BTCUSD, in closing order, in R where 1R = $30 base risk, after sizing). If that equity is below the average of its last 10 points, risk $7.50 (0.25x) on the new trade; otherwise $30. Fewer than 10 closed trades: $30. Entries, stops, targets and exits are unchanged.',
            "helper": "equity_sizing_v2.r3_v2_size",
        }
        # Default 1.0: the risk engine replaces this with r3_v2_size(closed trade history).
        md["risk_size_multiplier"] = 1.0
        md["risk_usd_default"] = 30
        cand.metadata = md
        return cand
