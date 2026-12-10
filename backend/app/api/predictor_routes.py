"""Owner endpoints for the Approval Predictor's opt-in (X-Admin-Key).

The owner chooses, per agent: off (default), shadow (score and log, still ask me) or auto
(approve for me when the score and amount are inside my limits). The limits are checked
here AND by the database (migration 0006), so the owner can make the model stricter than its
measured minimum threshold, never looser.
"""

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field

from app.agents.models import Agent
from app.api.deps import now, require_admin
from app.predictor.model import LinearModel
from app.predictor.models import AutoApproveSetting

router = APIRouter(prefix="/admin", tags=["predictor"], dependencies=[Depends(require_admin)])

DEFAULT_CAP_PAISE = 20_000  # ₹200: shown as the starting value, not used until opted in


class AutoApproveBody(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    mode: Literal["off", "shadow", "auto"]
    # Optional when turning it off (the old values are kept for next time).
    threshold: float | None = Field(default=None, lt=1)
    cap_paise: int | None = Field(default=None, gt=0)


def _view(agent_id: int, row: AutoApproveSetting | None, model: LinearModel | None, max_cap: int):
    return {
        "agent_id": agent_id,
        "mode": row.mode if row else "off",
        "threshold": row.threshold if row else (model.min_threshold if model else None),
        "cap_paise": row.cap_paise if row else min(DEFAULT_CAP_PAISE, max_cap),
        "updated_at": row.updated_at.isoformat() if row else None,
        "limits": {
            "min_threshold": model.min_threshold if model else None,
            "max_cap_paise": max_cap,
        },
        # How the model was trained and measured, labelled synthetic where it is.
        "model": None if model is None else {"version": model.version, "card": model.card},
    }


@router.get("/agents/{agent_id}/auto-approve")
async def get_auto_approve(agent_id: int, request: Request) -> dict:
    state = request.app.state
    async with state.sessionmaker() as session:
        if await session.get(Agent, agent_id) is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, f"agent {agent_id} not found")
        row = await session.get(AutoApproveSetting, agent_id)
        return _view(agent_id, row, state.predictor, state.settings.predictor_max_cap_paise)


@router.put("/agents/{agent_id}/auto-approve")
async def put_auto_approve(agent_id: int, body: AutoApproveBody, request: Request) -> dict:
    state = request.app.state
    model: LinearModel | None = state.predictor
    max_cap = state.settings.predictor_max_cap_paise
    async with state.sessionmaker() as session, session.begin():
        if await session.get(Agent, agent_id) is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, f"agent {agent_id} not found")
        row = await session.get(AutoApproveSetting, agent_id, with_for_update=True)

        threshold = body.threshold if body.threshold is not None else (row and row.threshold)
        cap = body.cap_paise if body.cap_paise is not None else (row and row.cap_paise)
        if body.mode != "off":
            # Turning it on needs a model and explicit, in-range limits.
            if model is None:
                raise HTTPException(status.HTTP_409_CONFLICT, "no predictor model is loaded")
            if threshold is None or cap is None:
                raise HTTPException(
                    status.HTTP_422_UNPROCESSABLE_CONTENT, "threshold and cap_paise are required"
                )
            if threshold < model.min_threshold:
                raise HTTPException(
                    status.HTTP_422_UNPROCESSABLE_CONTENT,
                    f"threshold must be at least {model.min_threshold} (the lowest value at "
                    "which the model met its precision target on validation data)",
                )
            if cap > max_cap:
                raise HTTPException(
                    status.HTTP_422_UNPROCESSABLE_CONTENT, f"cap_paise must be at most {max_cap}"
                )
        else:
            # Off always works, even with no model or no earlier values.
            threshold = threshold or (model.min_threshold if model else 0.99)
            cap = cap or min(DEFAULT_CAP_PAISE, max_cap)
            threshold = max(threshold, 0.5)
            cap = min(cap, max_cap)

        if row is None:
            row = AutoApproveSetting(agent_id=agent_id)
            session.add(row)
        row.mode = body.mode
        row.threshold = threshold
        row.cap_paise = cap
        row.updated_at = now(request)
        await session.flush()
        return _view(agent_id, row, model, max_cap)
