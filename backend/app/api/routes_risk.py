"""Challenge risk screen API. Read and edit the rules on the active account.

Saving merges onto the stored document. It does not rewrite other account
fields. The kill-switch route only moves level 0 and level 1; a higher
level stays where it is.
"""
from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from .deps import get_user_id
from ..risk.manager import PRESETS, default_rules
import hmac
import time
from datetime import datetime, timezone
from fastapi import Header

router = APIRouter(tags=["risk"])


class RulesIn(BaseModel):
    enabled: Optional[bool] = None
    preset: Optional[str] = None
    start_balance: Optional[float] = None
    daily_loss_usd: Optional[float] = None
    daily_basis: Optional[str] = None
    reset_time: Optional[str] = None
    timezone: Optional[str] = None
    max_dd_usd: Optional[float] = None
    max_dd_type: Optional[str] = None
    phase: Optional[str] = None
    min_trading_days: Optional[int] = None
    consistency_enabled: Optional[bool] = None
    consistency_pct: Optional[float] = None
    risk_pct: Optional[float] = None
    safety_margin: Optional[float] = None
    warn_fraction: Optional[float] = None
    max_positions: Optional[int] = None
    max_usd_exposure: Optional[float] = None
    max_spread_pips: Optional[float] = None
    news_blackout: Optional[bool] = None
    loss_cooldown_n: Optional[int] = None


class KillIn(BaseModel):
    engaged: bool


@router.get("/risk")
def risk_state(user_id: str = Depends(get_user_id)) -> Dict[str, Any]:
    from ..risk.runtime import screen_state
    try:
        state = screen_state(user_id)
    except Exception as exc:
        raise HTTPException(503, f"risk state unavailable ({type(exc).__name__})")
    state["defaults"] = default_rules()
    state["presets"] = {
        key: {"label": row["label"], "daily_loss_usd": row["daily_loss_usd"],
              "max_dd_usd": row["max_dd_usd"], "max_dd_type": row["max_dd_type"],
              "daily_basis": row["daily_basis"],
              "min_trading_days": row["min_trading_days"]}
        for key, row in PRESETS.items()
    }
    return state


@router.post("/risk/rules")
def risk_save(body: RulesIn, user_id: str = Depends(get_user_id)) -> Dict[str, Any]:
    from ..risk.runtime import save_rules
    patch = body.model_dump(exclude_none=True) if hasattr(body, "model_dump") else body.dict(exclude_none=True)
    try:
        rules = save_rules(user_id, patch)
    except RuntimeError as exc:
        raise HTTPException(409, str(exc))
    except Exception as exc:
        raise HTTPException(503, f"could not save rules ({type(exc).__name__})")
    return {"ok": True, "rules": rules}


class RegisterIn(BaseModel):
    url: str
    slot: Optional[int] = 1


@router.post("/bridge/register")
def bridge_register(body: RegisterIn, x_bridge_token: str = Header(default="")) -> Dict[str, Any]:
    """The bridge posts its current public URL. The token is MT5_BRIDGE_TOKEN.
    A missing or wrong token is rejected. The env URL stays the fallback.
    """
    from ..config import settings
    from ..db.store import get_store
    expected = settings.bridge_token or ""
    if not expected or not hmac.compare_digest(x_bridge_token or "", expected):
        raise HTTPException(401, "bad bridge token")
    url = (body.url or "").strip().rstrip("/")
    if not (url.startswith("https://") or url.startswith("http://")) or len(url) > 200:
        raise HTTPException(422, "url must be an http(s) address")
    if any(c in url for c in (" ", "\n", "\r")):
        raise HTTPException(422, "url is not usable")
    doc = {
        "url": url,
        "slot": int(body.slot or 1),
        "at": datetime.now(timezone.utc).isoformat(),
    }
    store = get_store()
    if store.get("settings", "bridge_registration"):
        store.update("settings", "bridge_registration", doc)
    else:
        store.create("settings", doc, doc_id="bridge_registration")
    from ..execution.mt5 import _reg_cache
    _reg_cache["at"] = 0.0
    return {"ok": True}


@router.get("/bridge/status")
def bridge_status(user_id: str = Depends(get_user_id)) -> Dict[str, Any]:
    """The SELECTED account's own bridge (per-account terminals); legacy
    global bridge only for non-package users."""
    from ..config import settings
    from ..execution.mt5 import bridge_get, registered_bridge_url
    from .routes_home import _selected_runtime
    rt, row = _selected_runtime(user_id)
    started = time.perf_counter()
    if rt is not None:
        health = rt.bget("/health", timeout=4)
        latency = round((time.perf_counter() - started) * 1000)
        return {
            "url_set": bool(rt.bridge_url or settings.bridge_url),
            "source": "account_bridge",
            "online": bool(health),
            "latency_ms": latency if health else None,
            "slot": (health or {}).get("slot"),
            "account": (row or {}).get("label") or rt.name,
            "login": rt.expected_login,
        }
    url = registered_bridge_url() or settings.bridge_url or ""
    health = bridge_get("/health", timeout=4) if url else None
    latency = round((time.perf_counter() - started) * 1000) if url else None
    return {
        "url_set": bool(url),
        "source": "registered" if registered_bridge_url() else ("env" if settings.bridge_url else "none"),
        "online": bool(health),
        "latency_ms": latency if health else None,
        "slot": (health or {}).get("slot"),
    }


@router.get("/risk/cockpit")
def risk_cockpit(user_id: str = Depends(get_user_id)) -> Dict[str, Any]:
    from ..risk.runtime import rules_for_account, screen_state
    from ..risk.cockpit import one_r_usd, pass_probability, required_daily
    from ..db.store import get_store
    from ..api.routes_accounts import active_account
    state = screen_state(user_id)
    rules = state.get("rules") or {}
    g = state.get("gauges") or {}
    try:
        account = active_account(user_id)
    except Exception:
        account = None
    rules = rules_for_account(account) if account else rules
    one = one_r_usd(float(rules.get("start_balance") or 0), float(rules.get("risk_pct") or 0))
    closed = []
    try:
        rows = get_store().list("signals", filters={"userId": user_id, "status": "CLOSED_MT5"},
                                order_by="createdAt", desc=True, limit=400)
        closed = [float(s["r_multiple"]) for s in rows if s.get("r_multiple") is not None]
    except Exception:
        closed = []
    target = g.get("target")
    profit = g.get("profit") or 0
    days_left = None
    deadline = rules.get("deadline")
    if deadline:
        try:
            end = datetime.fromisoformat(str(deadline).replace("Z", "+00:00"))
            days_left = max(0, (end.date() - datetime.now(timezone.utc).date()).days)
        except Exception:
            days_left = None
    sim_days = days_left if days_left and days_left > 0 else 20
    prob = {"probability": None, "reason": "risk percent is not set"}
    if one and target:
        prob = pass_probability(
            closed,
            profit_r=float(profit) / one,
            target_r=float(target) / one,
            daily_loss_r=float(rules.get("daily_loss_usd") or 0) / one,
            max_loss_r=float(rules.get("max_dd_usd") or 0) / one,
            days=sim_days,
        )
    return {
        "phase": rules.get("phase"),
        "profit": profit,
        "target": target,
        "days_left": days_left,
        "required_daily": required_daily(float(profit), target, days_left),
        "pass": prob,
        "one_r_usd": one,
        "level": state.get("level"),
    }


@router.post("/risk/kill")
def risk_kill(body: KillIn, user_id: str = Depends(get_user_id)) -> Dict[str, Any]:
    from ..risk.runtime import set_kill
    try:
        level = set_kill(user_id, body.engaged)
    except RuntimeError as exc:
        raise HTTPException(409, str(exc))
    except Exception as exc:
        raise HTTPException(503, f"kill switch unchanged ({type(exc).__name__})")
    return {"ok": True, "kill": level}
