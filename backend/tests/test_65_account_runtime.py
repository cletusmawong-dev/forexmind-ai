"""LILFISH + PROP package runtime guards (owner brief 2026-12-31).

Covers the pre-go-live hardening: per-account bridge routing, the
TERMINAL-LOGIN GUARD (row vs actual MT5 login - the 999686 incident), the
order_check dry-run gate before every placement, heartbeat alert throttling,
and per-account daily summaries at each account's own reset boundary.
NO real orders are involved anywhere - every bridge call is mocked.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pytest

import app.execution.accounts as acc
from app.execution.accounts import (
    AccountRuntime,
    accounts_monitor_tick,
    get_runtimes,
    _maybe_daily_summary,
    package_dispatch,
)


CFGY = Path(__file__).resolve().parents[1] / "config" / "account_profiles.yaml"


class FakeStore:
    def __init__(self) -> None:
        self.docs: Dict[str, dict] = {}

    def update(self, kind: str, doc_id: str, patch: dict) -> None:
        d = self.docs.setdefault(doc_id, {})
        d.update(patch)


@pytest.fixture()
def lilfish_rt(tmp_path) -> AccountRuntime:
    cfg = acc.load_profiles(force=True)
    acct = dict(cfg["accounts"]["LILFISH"])
    acct["trade_manager_state_file"] = str(tmp_path / "tm_l.json")
    acct["risk_state_file"] = str(tmp_path / "risk_l.json")
    rt = AccountRuntime("LILFISH", acct)
    return rt


def _snap(login: str = "1015613", equity: float = 5027.0) -> dict:
    return {"balance": equity, "equity": equity, "login": login,
            "server": "AquaFunded-Server", "connected": True,
            "trade_allowed": True, "bridge_up": True}


# ---------------------------------------------------------------------------
# 1. TERMINAL-LOGIN GUARD (the 999686 incident can never silently repeat)
# ---------------------------------------------------------------------------
def test_login_guard_mismatch_fails_closed(lilfish_rt, monkeypatch):
    rt = lilfish_rt                      # profile expects login 1015613
    monkeypatch.setattr(rt, "account_snapshot", lambda: _snap("999686"))
    ok, why = rt.verified_terminal_login()
    assert not ok
    assert "999686" in why and "1015613" in why


def test_login_guard_match_passes(lilfish_rt, monkeypatch):
    rt = lilfish_rt
    monkeypatch.setattr(rt, "account_snapshot", lambda: _snap("1015613"))
    ok, why = rt.verified_terminal_login()
    assert ok and why == ""


def test_login_guard_unset_profile_refuses(tmp_path):
    cfg = acc.load_profiles(force=True)
    acct = dict(cfg["accounts"]["PROP_PASS"])        # blue_guardian: no broker_login
    acct["trade_manager_state_file"] = str(tmp_path / "tm.json")
    rt = AccountRuntime("PROP_PASS", acct)
    ok, why = rt.verified_terminal_login()
    assert not ok and "unset" in why
    # the optional-snapshot form (heartbeat/dispatch reuse)
    ok2, why2 = rt.verified_terminal_login({"login": "1", "equity": 1.0, "balance": 1.0})
    assert not ok2 and "unset" in why2


def test_dispatch_refuses_on_terminal_mismatch(lilfish_rt, monkeypatch, tmp_path):
    """A signal while the terminal is on the WRONG login never reaches the
    broker: SKIPPED_BROKER_LOGIN_MISMATCH + the skip is counted."""
    rt = lilfish_rt
    rt.mode = "live"
    monkeypatch.setattr(rt, "account_snapshot", lambda: _snap("999686"))
    monkeypatch.setattr(acc, "account_for_strategy", lambda sid: rt)
    monkeypatch.setattr(rt, "resolve_broker_account", lambda: {"magic": 20260914})
    store = FakeStore()
    sig = {"id": "SIG-G1", "strategy_id": "strategy_us100_aplus_morning_k17",
           "market": "US100", "direction": "BUY", "entry": 21000.0,
           "sl": 20950.0, "metadata": {"order_type": "MARKET"}}
    out = package_dispatch(sig, "cletusmawa", store, )
    assert out is True
    assert store.docs["SIG-G1"]["execution_status"] == "SKIPPED_BROKER_LOGIN_MISMATCH"
    assert rt.counters["login_blocks"] == 1


# ---------------------------------------------------------------------------
# 2. per-account bridge routing (slot 2 on :8701 for PROP_PASS_AQUA)
# ---------------------------------------------------------------------------
def test_bpost_uses_the_account_bridge_url(tmp_path, monkeypatch):
    # owner mapping 2026-12-31: LILFISH -> the NEW slot-2 terminal (:8701)
    cfg = acc.load_profiles(force=True)
    acct = dict(cfg["accounts"]["LILFISH"])
    acct["trade_manager_state_file"] = str(tmp_path / "tm.json")
    rt = AccountRuntime("LILFISH", acct)
    assert rt.bridge_url == "http://172.18.0.1:8701"
    calls: List[Tuple[str, dict]] = []

    class FakeResp:
        status_code = 200

        def json(self):
            return {"ok": True, "retcode": 0}

    monkeypatch.setattr("requests.post",
                        lambda url, **kw: calls.append((url, kw)) or FakeResp())
    res = rt.bpost("/order_check", {"market": "XAUUSD"})
    assert res["ok"] is True and res["retcode"] == 0 and res["http_status"] == 200
    assert calls and calls[0][0].startswith("http://172.18.0.1:8701")
    assert calls[0][1]["headers"]["X-Bridge-Token"] == rt.bridge_token


def test_bget_falls_back_to_the_global_bridge(tmp_path, monkeypatch):
    # owner mapping 2026-12-31: PROP_PASS_AQUA -> the existing terminal on the
    # slot-1 global bridge (no bridge_url)
    cfg = acc.load_profiles(force=True)
    acct = dict(cfg["accounts"]["PROP_PASS_AQUA"])
    acct["trade_manager_state_file"] = str(tmp_path / "tm.json")
    rt = AccountRuntime("PROP_PASS_AQUA", acct)
    assert rt.bridge_url is None
    monkeypatch.setattr(acc, "bridge_get", lambda path, timeout=8: {"bid": 1})
    assert rt.bget("/quote?market=XAUUSD") == {"bid": 1}


def test_broker_broker_routes_via_its_runtime(tmp_path, monkeypatch):
    cfg = acc.load_profiles(force=True)
    acct = dict(cfg["accounts"]["LILFISH"])
    acct["trade_manager_state_file"] = str(tmp_path / "tm.json")
    rt = AccountRuntime("LILFISH", acct)
    sent: List[Tuple[str, dict]] = []
    monkeypatch.setattr(rt, "bpost",
                        lambda path, payload, timeout=15: sent.append((path, payload)) or {"ok": True})
    ok = rt.broker.close_position("PROP_PASS_AQUA", "123", lots=0.5, reason="x")
    assert ok and sent[0][0] == "/close" and sent[0][1]["volume"] == 0.5


# ---------------------------------------------------------------------------
# 3. order_check DRY-RUN gate (no order is ever sent on a failed verdict)
# ---------------------------------------------------------------------------
def _live_engine_env(rt: AccountRuntime, monkeypatch, chk: dict) -> None:
    """Make the dispatch path reach the order_check gate with mocks only."""
    monkeypatch.setattr(acc, "account_for_strategy", lambda sid: rt)
    monkeypatch.setattr(rt, "verified_terminal_login",
                        lambda snap=None: (True, ""))
    monkeypatch.setattr(rt, "account_snapshot",
                        lambda: _snap(rt.expected_login or "1015613"))
    monkeypatch.setattr(rt, "resolve_broker_account", lambda: {"magic": 20260914})
    monkeypatch.setattr(rt, "open_order_risk", lambda: ([], []))
    monkeypatch.setattr(rt, "spec_for", lambda m: acc.DEFAULT_SYMBOL_SPECS[m])
    monkeypatch.setattr(rt, "bpost",
                        lambda path, payload, timeout=15: chk if path == "/order_check"
                        else {"ok": True, "ticket": "111", "price": 21000.0})
    monkeypatch.setattr(rt.tm, "register_trade", lambda trade: True)
    monkeypatch.setattr(rt.tm, "on_order_filled",
                        lambda *a, **k: rt.tm.trades.get("111"))


def test_order_check_failure_blocks_the_order(lilfish_rt, monkeypatch):
    rt = lilfish_rt
    rt.mode = "live"
    chk = {"ok": False, "retcode": 10019, "comment": "no money"}
    _live_engine_env(rt, monkeypatch, chk)
    store = FakeStore()
    sig = {"id": "SIG-G2", "strategy_id": "strategy_us100_aplus_morning_k17",
           "market": "US100", "direction": "BUY", "entry": 21000.0,
           "sl": 20950.0, "metadata": {"order_type": "MARKET"}}
    assert package_dispatch(sig, "cletusmawa", store) is True
    assert store.docs["SIG-G2"]["execution_status"] == "SKIPPED_ORDER_CHECK_FAILED"
    assert rt.counters["broker_rejects"] and \
        rt.counters["broker_rejects"][0]["retcode"] == "10019"
    assert rt.counters["placed"] == 0


def test_order_check_pass_places_and_counts(lilfish_rt, monkeypatch):
    rt = lilfish_rt
    rt.mode = "live"
    _live_engine_env(rt, monkeypatch, {"ok": True, "retcode": 0, "comment": "ok"})
    store = FakeStore()
    sig = {"id": "SIG-G3", "strategy_id": "strategy_us100_aplus_morning_k17",
           "market": "US100", "direction": "BUY", "entry": 21000.0,
           "sl": 20950.0, "metadata": {"order_type": "MARKET"}}
    assert package_dispatch(sig, "cletusmawa", store) is True
    assert store.docs["SIG-G3"]["execution_status"] == "EXECUTED_MANAGED"
    assert rt.counters["placed"] == 1 and rt.counters["signals"] == 1


def test_bridge_circuit_breaker_fast_fails(tmp_path, monkeypatch):
    """A dead slot-2 bridge must not eat timeouts on every tick: after one
    failure the breaker stays open for 60s and bget/bpost fail instantly."""
    cfg = acc.load_profiles(force=True)
    acct = dict(cfg["accounts"]["LILFISH"])
    acct["trade_manager_state_file"] = str(tmp_path / "tm.json")
    rt = AccountRuntime("LILFISH", acct)
    calls = {"n": 0}

    class Boom:
        def __init__(self, *a, **k):
            raise RuntimeError("connection refused")

    def fake_get(url, **kw):
        calls["n"] += 1
        raise RuntimeError("connection refused")

    monkeypatch.setattr("requests.get", fake_get)
    t0 = __import__("time").time()
    for _ in range(5):
        assert rt.bget("/account") is None
    assert calls["n"] == 1                        # breaker open -> no more dials
    assert rt._bridge_down_until > t0
    assert rt.bpost("/order_check", {})["error"].startswith("bridge down")


def test_record_only_counts_as_a_risk_skip(lilfish_rt, monkeypatch):
    rt = lilfish_rt
    rt.mode = "record_only"
    monkeypatch.setattr(acc, "account_for_strategy", lambda sid: rt)
    store = FakeStore()
    sig = {"id": "SIG-G4", "strategy_id": "strategy_us100_aplus_morning_k17",
           "market": "US100", "direction": "BUY", "metadata": {}}
    assert package_dispatch(sig, "cletusmawa", store) is True
    assert rt.counters["risk_skips"]["RECORD_ONLY"] == 1


# ---------------------------------------------------------------------------
# 4. heartbeat + monitor alert throttling
# ---------------------------------------------------------------------------
def test_heartbeat_and_throttled_alerts(lilfish_rt, monkeypatch):
    rt = lilfish_rt
    monkeypatch.setattr(rt, "account_snapshot", lambda: _snap("999686"))
    monkeypatch.setattr(acc, "self_check_status", lambda: {"ok": True})
    rt._last_quote_ts["US100"] = __import__("time").time()
    hb = rt.heartbeat()
    assert hb["bridge_up"] and hb["login_ok"] is False
    fired = rt.monitor_alerts(hb)
    assert "login_ok" in fired
    # second pass within 15 min: throttled to nothing
    assert rt.monitor_alerts(hb) == []


def test_monitor_tick_never_raises(tmp_path, monkeypatch):
    cfg = acc.load_profiles(force=True)
    acct = dict(cfg["accounts"]["LILFISH"])
    acct["trade_manager_state_file"] = str(tmp_path / "tm.json")
    rt = AccountRuntime("LILFISH", acct)
    monkeypatch.setattr(acc, "enabled_runtimes", lambda: [rt])
    monkeypatch.setattr(rt, "heartbeat",
                        lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    out = accounts_monitor_tick()
    assert "error" in out["LILFISH"]


# ---------------------------------------------------------------------------
# 5. daily summary at the account's OWN reset boundary + counter reset
# ---------------------------------------------------------------------------
def test_daily_summary_at_utc_boundary_and_reset(lilfish_rt, monkeypatch):
    rt = lilfish_rt
    rt.counters["signals"] = 5
    rt.counters["placed"] = 2
    rt.counters["broker_rejects"] = [{"retcode": "1"}]
    rt.last_equity = 5027.0
    sent: List[Tuple[str, str]] = []
    monkeypatch.setattr(rt, "bget", lambda path, timeout=8: _snap("1015613"))
    import app.execution.accounts as m
    real_notify = m.settings.owner_user_id
    class FakeNotify:
        def __call__(self, uid, kind, title, body, **kw):
            sent.append((kind, body))
    monkeypatch.setattr("app.notifications.service.notify", FakeNotify())
    # 00:05 UTC: past the 00:00 boundary -> summary fires once
    now = datetime(2027, 1, 4, 0, 5, tzinfo=timezone.utc)
    _maybe_daily_summary(rt, now)
    assert sent and sent[0][0] == "DAILY_SUMMARY" and "Equity" in sent[0][1]
    assert rt.counters["signals"] == 0
    # same boundary again: no duplicate
    _maybe_daily_summary(rt, now)
    assert len(sent) == 1
    # before the next boundary: nothing
    _maybe_daily_summary(rt, now + timedelta(hours=1))
    assert len(sent) == 1
