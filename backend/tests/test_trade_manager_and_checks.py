"""Unit tests for TradeManager and StartupSelfCheck."""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from execution.startup_self_check import run_startup_self_check
from execution.trade_manager import (
    ManagedTrade,
    Quote,
    TradeManager,
    is_within_grace_window,
    make_signal_id,
)
from risk.lot_sizing import DEFAULT_SYMBOL_SPECS, SymbolSpec


class FakeBroker:
    def __init__(self) -> None:
        self.sl_mods: List[Tuple[str, str, float]] = []
        self.closes: List[Tuple[str, str, Optional[float], str]] = []
        self.cancels: List[Tuple[str, str, str]] = []

    def modify_sl(self, account_id: str, ticket: str, new_sl: float) -> bool:
        self.sl_mods.append((account_id, ticket, new_sl))
        return True

    def close_position(self, account_id: str, ticket: str, lots: Optional[float] = None, reason: str = "") -> bool:
        self.closes.append((account_id, ticket, lots, reason))
        return True

    def cancel_pending(self, account_id: str, ticket: str, reason: str = "") -> bool:
        self.cancels.append((account_id, ticket, reason))
        return True


def _load_profiles_yaml(path: Path) -> Dict[str, Any]:
    from risk.profile_loader import load_account_profiles
    return load_account_profiles(path)


def test_idempotency_grace_window_be_and_eod_flat(tmp_path: Path):
    broker = FakeBroker()
    state_file = tmp_path / "tm_state.json"
    tm = TradeManager(broker, state_file)

    t0 = datetime(2026, 7, 1, 14, 0, tzinfo=timezone.utc)  # 10:00 EDT
    assert is_within_grace_window(t0, t0 + timedelta(seconds=60), "5M") is True
    assert is_within_grace_window(t0, t0 + timedelta(seconds=300), "5M") is False

    sig_id = make_signal_id("LILFISH", "strategy_us100_aplus_morning_k17", "US100", t0.isoformat())
    trade = ManagedTrade(
        signal_id=sig_id,
        account_id="LILFISH",
        strategy_id="strategy_us100_aplus_morning_k17",
        symbol="US100",
        direction="BUY",
        order_type="MARKET",
        ticket="T100",
        status="OPEN",
        entry_price=21000.0,
        sl=20900.0,
        initial_risk_px=100.0,
        lots_initial=0.30,
        lots_remaining=0.30,
        created_at_utc=t0.isoformat(),
        filled_at_utc=t0.isoformat(),
        be_trigger_r=0.75,
        be_lock_r=0.15,
        flat_time_utc=datetime(2026, 7, 1, 19, 55, tzinfo=timezone.utc).isoformat(),
    )
    assert tm.register_trade(trade) is True
    assert tm.register_trade(trade) is False

    actions = tm.step(t0 + timedelta(minutes=20), {"US100": Quote(21080.0, 21082.0)})
    assert any("be_move:T100" in a for a in actions)
    assert broker.sl_mods[-1][2] == 21015.0

    tm2 = TradeManager(broker, state_file)
    tm2.reconcile_with_broker({"T100": 0.30}, {}, datetime(2026, 7, 1, 19, 55, tzinfo=timezone.utc))
    actions2 = tm2.step(datetime(2026, 7, 1, 19, 55, tzinfo=timezone.utc), {"US100": Quote(21120.0, 21122.0)})
    assert "eod_flat:T100" in actions2
    assert tm2.trades["T100"].status == "CLOSED"


def test_limit_expiry_partials_and_bg_2min_min_hold(tmp_path: Path):
    broker = FakeBroker()
    tm = TradeManager(broker, tmp_path / "tm_prop.json")
    t0 = datetime(2026, 7, 1, 10, 0, tzinfo=timezone.utc)

    pend = ManagedTrade(
        signal_id="SIG-PEND-1",
        account_id="LILFISH",
        strategy_id="strategy_s2b_xau_usdjpy_h1_1to2",
        symbol="XAUUSD",
        direction="BUY",
        order_type="LIMIT",
        ticket="L200",
        status="PENDING",
        entry_price=2640.0,
        sl=2615.0,
        initial_risk_px=25.0,
        lots_initial=0.12,
        lots_remaining=0.12,
        created_at_utc=t0.isoformat(),
        limit_expires_utc=(t0 + timedelta(hours=6)).isoformat(),
    )
    tm.register_trade(pend)
    acts = tm.step(t0 + timedelta(hours=6, minutes=1), {"XAUUSD": Quote(2650.0, 2650.5)})
    assert "cancel_expired:L200" in acts

    tr_bg = ManagedTrade(
        signal_id="SIG-BG-1",
        account_id="PROP_PASS",
        strategy_id="strategy_r3_tsmom_h1_limit_v2",
        symbol="XAUUSD",
        direction="BUY",
        order_type="MARKET",
        ticket="T300",
        status="OPEN",
        entry_price=2650.0,
        sl=2640.0,
        initial_risk_px=10.0,
        lots_initial=0.10,
        lots_remaining=0.10,
        created_at_utc=t0.isoformat(),
        filled_at_utc=t0.isoformat(),
        min_hold_seconds=120,
        partial_tps=[{"name": "tp1", "price": 2660.0, "fraction": 0.5, "move_be": True, "be_lock_r": 0.0, "done": False}],
    )
    tm.register_trade(tr_bg)
    acts_early = tm.step(t0 + timedelta(seconds=60), {"XAUUSD": Quote(2661.0, 2661.5)})
    assert acts_early == []
    acts_ok = tm.step(t0 + timedelta(seconds=125), {"XAUUSD": Quote(2661.0, 2661.5)})
    assert any(a.startswith("partial:T300:tp1:0.05") for a in acts_ok)
    assert any(a.startswith("be_after_partial:T300") for a in acts_ok)


def test_startup_self_check_accepts_valid_and_rejects_qqq_proxy(tmp_path: Path):
    cfg = _load_profiles_yaml(Path(__file__).resolve().parents[1] / "config" / "account_profiles.yaml")
    reg_ids = set(cfg["accounts"]["LILFISH"]["strategy_ids"]) | set(cfg["accounts"]["PROP_PASS"]["strategy_ids"])

    for name, acct in cfg["accounts"].items():
        for key in ("phase_state_file", "risk_state_file", "trade_manager_state_file"):
            if key in acct:
                acct[key] = str(tmp_path / f"{name}_{key}.json")

    rep_ok = run_startup_self_check(
        profiles_config=cfg,
        registered_strategy_ids=reg_ids,
        symbol_specs=DEFAULT_SYMBOL_SPECS,
        state_dir=tmp_path / "state",
        feed_bar_counts={"US100:5M": 2500, "XAUUSD:1H": 1200},
        min_bars_by_feed={"US100:5M": 1600, "XAUUSD:1H": 600},
        feed_last_bar_utc={"US100:5M": datetime.now(timezone.utc)},
    )
    assert rep_ok.ok is True, f"Unexpected errors: {rep_ok.errors}"

    bad_specs = dict(DEFAULT_SYMBOL_SPECS)
    bad_specs["US100"] = SymbolSpec("US100", "QQQ", 0.01, 0.10, 10.0)
    rep_bad = run_startup_self_check(cfg, reg_ids, bad_specs, tmp_path / "state")
    assert rep_bad.ok is False
    assert any(e.name == "spec:US100_no_proxy" for e in rep_bad.errors)
