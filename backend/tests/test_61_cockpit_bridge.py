"""Cockpit probability, protective stops, and bridge URL registration."""
from datetime import datetime, timedelta, timezone

import pytest

from app.risk import cockpit as C


def test_probability_is_none_without_enough_trades():
    out = C.pass_probability([1, -1, 1], profit_r=0, target_r=8, daily_loss_r=5, max_loss_r=10)
    assert out["probability"] is None
    assert out["trades"] == 3


def test_a_winning_sample_passes_more_often_than_a_losing_one():
    wins = [1.2] * 12
    losses = [-1.0] * 12
    good = C.pass_probability(wins, profit_r=0, target_r=4, daily_loss_r=5, max_loss_r=10, days=10, seed=1)
    bad = C.pass_probability(losses, profit_r=0, target_r=4, daily_loss_r=5, max_loss_r=10, days=10, seed=1)
    assert good["probability"] > 0.8
    assert bad["probability"] == 0


def test_probability_is_stable_for_a_seed():
    rs = [1, -1, 0.5, 1.5, -0.5, 2, -1, 0.8]
    a = C.pass_probability(rs, profit_r=1, target_r=6, daily_loss_r=4, max_loss_r=8, seed=3)
    b = C.pass_probability(rs, profit_r=1, target_r=6, daily_loss_r=4, max_loss_r=8, seed=3)
    assert a == b
    assert 0 <= a["probability"] <= 1


def test_required_daily():
    assert C.required_daily(100, 400, 10) == 30
    assert C.required_daily(400, 400, 10) == 0
    assert C.required_daily(100, 400, None) is None


def test_breakeven_only_tightens_and_only_in_profit():
    # BUY at a loss: do not move the stop up to entry (it would be through price).
    assert C.next_stop(1.10, 1.09, 1.08, True, 0.02, 0, None) is None
    # BUY one R in profit: stop moves to entry, which is above the old stop.
    assert C.next_stop(1.10, 1.12, 1.08, True, 0.02, 1.0, None) == pytest.approx(1.10)
    # Already at breakeven: nothing to do.
    assert C.next_stop(1.10, 1.12, 1.10, True, 0.02, 1.0, None) is None
    # Trail pulls the stop up behind price, still under the current price.
    trailed = C.next_stop(1.10, 1.14, 1.10, True, 0.02, 1.0, 0.5)
    assert trailed == pytest.approx(1.13)
    # SELL trail moves the stop down, still above the price.
    sold = C.next_stop(1.10, 1.06, 1.12, False, 0.02, 1.0, 0.5)
    assert sold == pytest.approx(1.07)


def test_bridge_status_authenticated_returns_200(monkeypatch, fresh_store):
    """GET /api/bridge/status must answer 200 for a real session.

    The route times the bridge health call. A missing `time` import used to
    500 with NameError before any status body was returned.
    """
    from fastapi.testclient import TestClient
    from app.config import settings
    from app.core.security import issue_token
    from app.execution import mt5 as X
    from app.main import app

    fresh_store.create("users", {"email": "owner@x.io", "status": "active"}, doc_id="u1")
    monkeypatch.setattr(settings, "bridge_url", "http://bridge.example", raising=False)
    monkeypatch.setattr(X, "bridge_get", lambda path, timeout=8: {"ok": True, "slot": 1})
    X._reg_cache["at"] = 0.0
    X._reg_cache["url"] = None
    client = TestClient(app)
    r = client.get("/api/bridge/status", headers={"Authorization": f"Bearer {issue_token('u1')}"})
    assert r.status_code == 200
    body = r.json()
    assert body["online"] is True
    assert body["url_set"] is True
    assert body["source"] == "env"
    assert isinstance(body["latency_ms"], int)
    assert body["slot"] == 1


def test_register_rejects_a_bad_token(monkeypatch, fresh_store):
    from fastapi.testclient import TestClient
    from app.config import settings
    from app.main import app
    monkeypatch.setattr(settings, "bridge_token", "secret-token", raising=False)
    client = TestClient(app)
    no = client.post("/api/bridge/register", json={"url": "https://example.trycloudflare.com"},
                     headers={"X-Bridge-Token": "nope"})
    assert no.status_code == 401
    ok = client.post("/api/bridge/register", json={"url": "https://fresh.trycloudflare.com", "slot": 1},
                     headers={"X-Bridge-Token": "secret-token"})
    assert ok.status_code == 200
    bad = client.post("/api/bridge/register", json={"url": "file:///etc/passwd"},
                      headers={"X-Bridge-Token": "secret-token"})
    assert bad.status_code == 422


def test_registered_url_beats_the_env_fallback(monkeypatch, fresh_store):
    from app.config import settings
    from app.execution import mt5 as X
    monkeypatch.setattr(settings, "bridge_url", "http://old.example", raising=False)
    fresh_store.create("settings", {
        "url": "https://new.trycloudflare.com",
        "at": datetime.now(timezone.utc).isoformat(),
    }, doc_id="bridge_registration")
    X._reg_cache["at"] = 0
    assert X.registered_bridge_url() == "https://new.trycloudflare.com"
    assert X._bridge_target()[0] == "https://new.trycloudflare.com"


def test_stale_registration_falls_back(monkeypatch, fresh_store):
    from app.config import settings
    from app.execution import mt5 as X
    monkeypatch.setattr(settings, "bridge_url", "http://old.example", raising=False)
    old = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
    fresh_store.create("settings", {"url": "https://stale.trycloudflare.com", "at": old},
                       doc_id="bridge_registration")
    X._reg_cache["at"] = 0
    assert X.registered_bridge_url() is None
    assert X._bridge_target()[0] == "http://old.example"


def test_tunnel_url_is_read_from_the_log(tmp_path, monkeypatch):
    """Load discover_public_url without importing MetaTrader5."""
    import os
    from pathlib import Path
    log = tmp_path / "cloudflared.log"
    log.write_text("old https://aaa.trycloudflare.com\nnow https://bbb.trycloudflare.com\n", encoding="utf-8")
    monkeypatch.setenv("CLOUDFLARED_LOG", str(log))
    monkeypatch.setenv("TUNNEL_URL_FILE", str(tmp_path / "missing.txt"))
    monkeypatch.delenv("BRIDGE_PUBLIC_URL", raising=False)
    bridge = Path(__file__).resolve().parents[2] / "vps-bridge" / "bridge.py"
    source = bridge.read_text(encoding="utf-8")
    start = source.index("def discover_public_url")
    lines = source[start:].splitlines()
    body = [lines[0]]
    for line in lines[1:]:
        if line.startswith("def ") or line.startswith("if __name__"):
            break
        body.append(line)
    ns = {"os": os, "__file__": str(bridge)}
    exec("\n".join(body), ns)
    assert ns["discover_public_url"]() == "https://bbb.trycloudflare.com"
