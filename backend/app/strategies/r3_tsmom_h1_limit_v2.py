"""
R3 Engine 1 — Pullback-Limit Time-Series Momentum on H1 (TSMOM-H1-LIM), XAUUSD / US100 / BTCUSD.
Source: round3/run_forward_2026_r3.py (build_h1mom_signals, run_engine1_m15), round3/engine_r3.py
(simulate_trades), round3/LOCKED_RULES_ROUND3.md.

Rules
-----
* D1 trend (last CLOSED daily candle, UTC days): close > EMA20 -> longs only; close < EMA20 -> shorts only.
* Z = (Close - Close[10]) / (ATR14 * sqrt(10)); volatility filter ATR14/ATR50 >= 0.90 (Wilder ATR).
* Long: D1 long AND Z > +1.1 AND vol ok. Short: D1 short AND Z < -1.1 AND vol ok. (first 60 H1 bars ignored)
* Entry: LIMIT 0.75*ATR14 better than the signal close (buy at close-0.75 ATR, sell at close+0.75 ATR),
  cancel if unfilled after 6 hours.
* SL = 3.0*ATR14 from the fill price. Partial: close 50% at +1R, move SL to breakeven. TP = +3R (rest).
* Time exit: after 96 h in trade, or Friday 20:00 UTC.
* Skip if stop distance < instrument minimum (XAUUSD/US100 0.15% of price, BTCUSD 0.40%).
* Max 1 open per symbol; portfolio max 2 open across R3 engines (trade manager / risk engine).

TRADE-MANAGER REQUIREMENTS: limit order at metadata.limit_price, cancel after 6 h; 50% partial at +1R and
SL to breakeven; exit after 96 h or Friday 20:00 UTC.

Data: df = COMPLETED H1 bars indexed by bar OPEN time in UTC. If the engine supplies M15 bars, they are
resampled to H1 internally.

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


class R3TsmomH1LimitV2(BaseStrategy):
    id = "strategy_r3_tsmom_h1_limit"
    name = "R3 H1 Pullback-Limit TSMOM (D1 EMA20 trend)"
    short_name = "R3-TSMOM-H1"
    description = (
        "XAUUSD/US100/BTCUSD H1 momentum: trade only with the last closed D1 candle vs D1 EMA20; trigger when "
        "Z=(C-C[10])/(ATR14*sqrt(10)) exceeds +1.1 (long) or -1.1 (short) and ATR14/ATR50 >= 0.90. "
        "Place a LIMIT 0.75 ATR better than the signal close, cancel after 6 h. SL 3 ATR from fill; close 50% at "
        "+1R and move SL to breakeven; TP +3R on the rest; exit after 96 h or Friday 20:00 UTC. "
        "TRADE MANAGER MUST: place/cancel the limit order, manage the partial and breakeven, apply time exits."
    )
    version = "1.0"
    markets = ["XAUUSD", "US100", "BTCUSD"]
    timeframes = ["1H"]
    min_bars = 1500   # ~63 trading days of H1: D1 EMA20 settled

    MIN_STOP_PCT = {"XAUUSD": 0.0015, "US100": 0.0015, "BTCUSD": 0.0040}

    base_params: Dict[str, Any] = {
        "d1_ema": 20,
        "mom_lookback": 10,
        "z_threshold": 1.1,
        "atr_fast": 14,
        "atr_slow": 50,
        "vol_ratio_min": 0.90,
        "limit_offset_atr": 0.75,
        "limit_valid_hours": 6,
        "stop_atr": 3.0,
        "partial_r": 1.0,
        "partial_fraction": 0.5,
        "tp_r": 3.0,
        "max_hold_hours": 96,
        "friday_exit_hour_utc": 20,
        "warmup_bars": 60,
    }
    experiment_variables: Dict[str, Any] = {
        "z_threshold": {"type": "float", "min": 0.8, "max": 1.6},
        "limit_offset_atr": {"type": "float", "min": 0.25, "max": 1.5},
        "vol_ratio_min": {"type": "float", "min": 0.7, "max": 1.1},
        "stop_atr": {"type": "float", "min": 2.0, "max": 4.0},
        "tp_r": {"type": "float", "min": 2.0, "max": 5.0},
    }

    def compute(self, df: pd.DataFrame, params: Dict[str, Any]) -> Dict[str, Any]:
        idx = _utc_index(df)
        x = pd.DataFrame({k: df[k].to_numpy(float) for k in ("open", "high", "low", "close")}, index=idx)
        if len(idx) > 2 and np.median(np.diff(idx.asi8) / 60e9) < 45:
            x = x.resample("1h", label="left", closed="left").agg(
                {"open": "first", "high": "max", "low": "min", "close": "last"}).dropna(subset=["open"])
        c = x["close"].to_numpy(); h = x["high"].to_numpy(); l = x["low"].to_numpy()
        n = len(x)
        a_f = _atr(h, l, c, int(params["atr_fast"]))
        a_s = _atr(h, l, c, int(params["atr_slow"]))
        lb = int(params["mom_lookback"])
        c_prev = np.roll(c, lb); c_prev[:lb] = np.nan
        with np.errstate(divide="ignore", invalid="ignore"):
            z = (c - c_prev) / (a_f * np.sqrt(lb))
        vol_ratio = a_f / np.maximum(a_s, 1e-12)
        vol_ok = vol_ratio >= float(params["vol_ratio_min"])

        # D1 from H1, UTC days; trend of the most recently CLOSED daily candle at the H1 close
        d1 = x.resample("1D").agg({"open": "first", "high": "max", "low": "min", "close": "last"}).dropna(subset=["open"])
        d1c = d1["close"].to_numpy()
        d1_tr = np.where(d1c > pd.Series(d1c).ewm(span=int(params["d1_ema"]), adjust=False).mean().to_numpy(), 1, -1)
        htf = pd.DataFrame({"avail": (d1.index + pd.Timedelta(days=1)).as_unit("ns"), "tr": d1_tr})
        # align_htf uses the H1 bar OPEN time as availability time
        left = pd.DataFrame({"t": x.index.as_unit("ns"), "pos": np.arange(n)})
        mrg = pd.merge_asof(left, htf, left_on="t", right_on="avail", direction="backward")
        tr = mrg["tr"].fillna(0).to_numpy()

        zt = float(params["z_threshold"])
        sig = np.where((tr == 1) & (z > zt) & vol_ok, 1, np.where((tr == -1) & (z < -zt) & vol_ok, -1, 0))
        sig[: int(params["warmup_bars"])] = 0

        # map H1 results back onto df rows (identity when df is H1)
        if len(x) == len(df) and x.index.equals(idx):
            rows = np.arange(n)
            pos_in_h1 = np.arange(n)
        else:
            key = idx.floor("1h")
            pos_in_h1 = x.index.get_indexer(key)
            # signal only on the last M15 bar of each hour
            last_of_hour = np.r_[key[1:] != key[:-1], True]
            rows = np.where(last_of_hour, pos_in_h1, -1)
        full_sig = np.zeros(len(df), dtype=int)
        full_atr = np.full(len(df), np.nan)
        full_z = np.full(len(df), np.nan)
        full_tr = np.zeros(len(df))
        full_vr = np.full(len(df), np.nan)
        ok = rows >= 0
        full_sig[ok] = sig[rows[ok]]
        full_atr[ok] = a_f[rows[ok]]
        full_z[ok] = z[rows[ok]]
        full_tr[ok] = tr[rows[ok]]
        full_vr[ok] = vol_ratio[rows[ok]]
        return {"sig": full_sig, "atr": full_atr, "z": full_z, "trend": full_tr, "vol_ratio": full_vr,
                "close": df["close"].to_numpy(float), "index": idx}

    def detect_on_bar(self, state: Dict[str, Any], i: int) -> Optional[Dict[str, Any]]:
        s = int(state["sig"][i])
        if s == 0 or np.isnan(state["atr"][i]) or state["atr"][i] <= 0:
            return None
        return {"direction": "BUY" if s == 1 else "SELL", "i": i}

    def calculate_risk(self, df, state, i, direction, params) -> Dict[str, float]:
        d = 1 if direction == "BUY" else -1
        atr = float(state["atr"][i])
        entry = float(state["close"][i]) - d * float(params["limit_offset_atr"]) * atr
        dist = float(params["stop_atr"]) * atr
        sl = entry - d * dist
        return {"entry": entry, "sl": sl, "risk": dist}

    def calculate_targets(self, entry: float, risk: float, direction: str,
                          params: Dict[str, Any]) -> List[float]:
        s = 1.0 if direction == "BUY" else -1.0
        # nearest first: partial at +1R, final TP at +3R
        return [entry + s * risk * float(params["partial_r"]), entry + s * risk * float(params["tp_r"])]

    def _build_base_candidate(self, state, i, event, df, market, timeframe, params,
                        higher_frames, score_context) -> Optional[Candidate]:
        direction = event["direction"]
        rk = self.calculate_risk(df, state, i, direction, params)
        if rk["risk"] <= 0:
            return None
        if rk["risk"] < self.MIN_STOP_PCT.get(market, 0.0) * rk["entry"]:
            return None
        tps = self.calculate_targets(rk["entry"], rk["risk"], direction, params)
        checks, analysis = self.explain_signal(state, i, direction, params, {})
        bar_close = state["index"][i] + pd.Timedelta(hours=1)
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
            score_components={"momentum_z": 40.0, "d1_trend": 20.0},
            checks=checks,
            analysis=analysis,
            params={},
            params_version=self.version,
            extra={},
            metadata={
                "source": "Round 3 Engine 1 TSMOM-H1-LIM (locked)",
                "order_type": "LIMIT",
                "limit_price": rk["entry"],
                "signal_close": float(state["close"][i]),
                "limit_valid_from_utc": str(bar_close),
                "limit_expires_utc": str(bar_close + pd.Timedelta(hours=int(params["limit_valid_hours"]))),
                "sl_tp_note": "SL = 3 ATR and TPs are measured from the actual fill price; if the limit fills better (gap), shift SL/TP with the fill",
                "trade_management": {
                    "partial": "close 50% at TP1 (+1R), move SL on the rest to breakeven (entry)",
                    "final": "remaining 50% at TP2 (+3R)",
                    "time_exit": "close after 96 h in trade",
                    "friday_exit": "close Friday 20:00 UTC",
                    "max_open_per_symbol": 1,
                    "portfolio_max_open_r3": 2,
                },
                "risk_usd_default": 30,
            },
        )

    def explain_signal(self, state, i, direction, params, extra):
        d = 1 if direction == "BUY" else -1
        z = float(state["z"][i]); vr = float(state["vol_ratio"][i]); tr = int(state["trend"][i])
        checks = [
            {"label": "D1 close vs D1 EMA20 trend aligned", "ok": tr == d,
             "detail": f"D1 trend={'up' if tr == 1 else 'down'}"},
            {"label": f"Momentum Z {'>' if d == 1 else '<'} {'+' if d == 1 else '-'}{params['z_threshold']}",
             "ok": (z > float(params["z_threshold"])) if d == 1 else (z < -float(params["z_threshold"])),
             "detail": f"Z={z:.2f}"},
            {"label": "ATR14/ATR50 >= 0.90", "ok": vr >= float(params["vol_ratio_min"]), "detail": f"ratio={vr:.2f}"},
        ]
        lim = float(state["close"][i]) - d * float(params["limit_offset_atr"]) * float(state["atr"][i])
        analysis = (f"{direction} H1 momentum (Z={z:.2f}) with D1 EMA20 trend. Limit {'buy' if d == 1 else 'sell'} at "
                    f"{lim:.5g} (0.75 ATR pullback, valid 6 h), SL 3 ATR, 50% at +1R then breakeven, rest at +3R.")
        return checks, analysis

    def tp_rrs(self, params) -> List[float]:
        return [float(params["partial_r"]), float(params["tp_r"])]

    # V2 identity and sizing
    id = 'strategy_r3_tsmom_h1_limit_v2'
    name = 'R3 H1 Pullback-Limit TSMOM (D1 EMA20 trend) v2 (drawdown sizing)'
    short_name = 'R3-TSMOM-H1-V2'
    description = 'XAUUSD/US100/BTCUSD H1 momentum: trade only with the last closed D1 candle vs D1 EMA20; trigger when Z=(C-C[10])/(ATR14*sqrt(10)) exceeds +1.1 (long) or -1.1 (short) and ATR14/ATR50 >= 0.90. Place a LIMIT 0.75 ATR better than the signal close, cancel after 6 h. SL 3 ATR from fill; close 50% at +1R and move SL to breakeven; TP +3R on the rest; exit after 96 h or Friday 20:00 UTC. TRADE MANAGER MUST: place/cancel the limit order, manage the partial and breakeven, apply time exits. V2: R3 v2 sizing: before each new entry, build the ACTUAL equity curve of all closed R3 trades (both engines, XAUUSD+US100+BTCUSD, in closing order, in R where 1R = $30 base risk, after sizing). If that equity is below the average of its last 10 points, risk $7.50 (0.25x) on the new trade; otherwise $30. Fewer than 10 closed trades: $30. Entries, stops, targets and exits are unchanged.'
    version = '2.0'
    base_params = {'d1_ema': 20, 'mom_lookback': 10, 'z_threshold': 1.1, 'atr_fast': 14, 'atr_slow': 50, 'vol_ratio_min': 0.9, 'limit_offset_atr': 0.75, 'limit_valid_hours': 6, 'stop_atr': 3.0, 'partial_r': 1.0, 'partial_fraction': 0.5, 'tp_r': 3.0, 'max_hold_hours': 96, 'friday_exit_hour_utc': 20, 'warmup_bars': 60, 'ec_sizing_curve': 'actual', 'ec_sizing_lookback': 10, 'ec_sizing_reduced_mult': 0.25, 'base_risk_usd': 30}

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
