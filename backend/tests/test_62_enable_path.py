"""The admin enable path (trading_permission -> enabled) must be COMPLETEABLE.

Bug found 2026-12-09 while arming live execution: authorization_requirements
read goals.mt5_verified but NOTHING in the app ever set it - can_enable could
never pass, so POST /admin/users/{id}/trading {"permission": "enabled"} was
unreachable (409 forever). Fix: a real PC-connector hello WITH an account
stamps mt5_verified, and a VPS-mode owner whose bridge answers a live /health
probe is verified by reality.
"""
from __future__ import annotations

import pytest


@pytest.fixture()
def perm_store(monkeypatch, tmp_path):
    from app.db.store import LocalStore
    from app.db import store as store_mod
    store = LocalStore(path=str(tmp_path / "db.json"))
    monkeypatch.setattr(store_mod, "_store", store)
    from app.core import permissions as P
    monkeypatch.setattr(P, "get_store", lambda: store)
    store.create("users", {"id": "boss", "role": "admin",
                           "trading_permission": "setup"})
    store.create("agent_goals", {"userId": "boss",
                                 "execution_mode": "vps"}, doc_id="g1")
    store.create("settings", {"userId": "boss", "kind": "risk",
                              "risk_per_trade_pct": 1.0})
    from app.config import settings
    monkeypatch.setattr(settings, "bridge_url", "http://fake-bridge:8700")
    return store


def _req(monkeypatch, bridge_alive):
    from app.execution import mt5 as X
    monkeypatch.setattr(X, "bridge_get",
                        (lambda p, timeout=8: {"ok": True}) if bridge_alive
                        else (lambda p, timeout=8: None))
    from app.core.permissions import authorization_requirements
    return authorization_requirements("boss")


def test_bridge_alive_verifies_mt5(perm_store, monkeypatch):
    req = _req(monkeypatch, bridge_alive=True)
    assert req["mt5_verified"] is True
    assert req["admin_approved"] is True          # permission is at "setup"


def test_dead_bridge_stays_unverified(perm_store, monkeypatch):
    req = _req(monkeypatch, bridge_alive=False)
    assert req["mt5_verified"] is False


def test_explicit_flag_still_wins(perm_store, monkeypatch):
    perm_store.update("agent_goals", "g1", {"mt5_verified": True})
    req = _req(monkeypatch, bridge_alive=False)   # flag truth even if probe fails
    assert req["mt5_verified"] is True


def test_connector_hello_with_account_stamps_verified(perm_store, monkeypatch):
    from app.execution.mt5 import _touch_connector
    _touch_connector("boss", machine="WIN-PC",
                     account={"login": 963812, "server": "AquaFunded-Server"})
    goals = perm_store.get("agent_goals", "g1")
    assert goals["mt5_verified"] is True
    assert goals["mt5_account"]["login"] == 963812


def test_enable_path_completes(monkeypatch, perm_store):
    """The full chain: setup -> (bridge alive) -> enabled is reachable."""
    from app.execution import mt5 as X
    monkeypatch.setattr(X, "bridge_get",
                        lambda p, timeout=8: {"ok": True})
    from app.api import routes_admin as A
    monkeypatch.setattr(A, "get_store", lambda: perm_store)
    ok, why = A.can_enable("boss")
    assert ok, why
