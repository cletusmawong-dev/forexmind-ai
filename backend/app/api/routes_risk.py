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
