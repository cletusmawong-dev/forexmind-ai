"""Env gate + fail-closed DB probe must block every execution path."""
import pytest


@pytest.fixture
def armed_db(monkeypatch):
    from app.execution import mt5
    s = mt5.settings
    monkeypatch.setattr(mt5, "_goals_doc", lambda uid: {"execution_mode": "vps",
                                                        "execution_enabled": True})
    called = []
    monkeypatch.setattr(mt5.requests, "post", lambda *a, **k: called.append(a))
    return mt5, s, called


def _assert_blocked(mt5, called):
    assert mt5.exec_hard_off() is True
    assert mt5.user_mode("u") == "off"
    assert mt5.execution_enabled("u") is False
    assert mt5.modify_sl("u", 1, 1.0)["ok"] is False
    assert mt5.close_position("u", 1)["ok"] is False
    assert mt5.partial_close_position("u", 1, fraction=0.5)["ok"] is False
    mt5.execute_signal({"market": "EURUSD"}, "u")
    assert called == []


@pytest.mark.parametrize("over", [
    {"signals_only": True},
    {"execution_mode": "off"},
    {"execution_kill_switch_default": True},
    {"bridge_url": ""},
])
def test_any_missing_env_condition_blocks(armed_db, monkeypatch, over):
    mt5, s, called = armed_db
    base = {"signals_only": False, "execution_mode": "mt5_bridge",
            "execution_kill_switch_default": False, "bridge_url": "http://never"}
    base.update(over)
    for k, v in base.items():
        monkeypatch.setattr(s, k, v)
    _assert_blocked(mt5, called)


def test_fully_armed_env_opens_gate(armed_db, monkeypatch):
    mt5, s, _ = armed_db
    for k, v in {"signals_only": False, "execution_mode": "mt5_bridge",
                 "execution_kill_switch_default": False, "bridge_url": "http://x"}.items():
        monkeypatch.setattr(s, k, v)
    assert mt5.exec_hard_off() is False


def test_db_down_fails_closed(armed_db, monkeypatch):
    mt5, s, called = armed_db
    for k, v in {"signals_only": False, "execution_mode": "mt5_bridge",
                 "execution_kill_switch_default": False, "bridge_url": "http://x"}.items():
        monkeypatch.setattr(s, k, v)

    def boom():
        raise RuntimeError("supabase down")
    monkeypatch.setattr(mt5, "get_store", boom)
    assert mt5._db_ok() is False
    mt5.execute_signal({"market": "EURUSD", "id": "x"}, "u")
    assert called == []
