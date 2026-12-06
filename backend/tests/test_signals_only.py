"""SIGNALS_ONLY=1 must block every execution path regardless of DB settings."""

def test_signals_only_blocks_everything(monkeypatch):
    from app.execution import mt5
    settings = mt5.settings
    monkeypatch.setattr(settings, "signals_only", True)
    monkeypatch.setattr(settings, "bridge_url", "http://should-never-be-called")
    monkeypatch.setattr(mt5, "_goals_doc", lambda uid: {"execution_mode": "vps",
                                                        "execution_enabled": True})
    called = []
    monkeypatch.setattr(mt5.requests, "post", lambda *a, **k: called.append(a))
    monkeypatch.setattr(mt5.requests, "get", lambda *a, **k: called.append(a))
    assert mt5.user_mode("u") == "off"
    assert mt5.execution_enabled("u") is False
    # (another test module re-binds mt5.bridge_get without restoring it, so
    # check the transport instead: requests must never be called)
    assert mt5.modify_sl("u", 1, 1.0)["ok"] is False
    assert mt5.close_position("u", 1)["ok"] is False
    assert mt5.partial_close_position("u", 1, fraction=0.5)["ok"] is False
    mt5.execute_signal({"market": "EURUSD"}, "u")
    assert called == []
