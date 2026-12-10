"""Owner-side endpoints (X-Admin-Key). The dashboard (Phase 6) will call these."""

from datetime import time, timedelta
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select

from app.agents import service as agents
from app.agents.tokens import ALL_SCOPES
from app.api.agent_routes import serialize_loaded
from app.api.deps import now, require_admin
from app.payments import service as payments
from app.payments.models import Approval, ApprovalStatus, PaymentRequest
from app.policy import service as policies
from app.policy.model import Policy

router = APIRouter(prefix="/admin", tags=["admin"], dependencies=[Depends(require_admin)])


class CreateAgentBody(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    user_id: int = Field(gt=0)
    name: str = Field(min_length=1, max_length=100)
    scopes: list[str] = Field(default_factory=lambda: list(ALL_SCOPES))
    ttl_days: int | None = Field(default=None, gt=0, le=365)


@router.post("/agents", status_code=201)
async def create_agent(body: CreateAgentBody, request: Request) -> dict:
    settings = request.app.state.settings
    ttl = timedelta(days=body.ttl_days or settings.agent_token_ttl_days)
    try:
        async with request.app.state.sessionmaker() as session, session.begin():
            agent, token = await agents.create_agent(
                session,
                user_id=body.user_id,
                name=body.name,
                scopes=body.scopes,
                ttl=ttl,
                now=now(request),
            )
    except agents.AgentError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from None
    return {
        "agent_id": agent.id,
        "token": token,  # shown ONCE; only its hash is stored
        "token_prefix": agent.token_prefix,
        "scopes": agent.scopes,
        "expires_at": agent.expires_at.isoformat(),
    }


@router.post("/agents/{agent_id}/revoke")
async def revoke_agent(agent_id: int, request: Request) -> dict:
    try:
        async with request.app.state.sessionmaker() as session, session.begin():
            agent = await agents.revoke_agent(session, agent_id, now(request))
    except agents.AgentError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from None
    return {"agent_id": agent.id, "revoked_at": agent.revoked_at.isoformat()}


class CreatePolicyBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    agent_id: int = Field(gt=0)
    source_text: str = Field(default="", max_length=2000)
    policy: dict  # validated strictly by Policy.parse below


@router.post("/policies", status_code=201)
async def create_policy(body: CreatePolicyBody, request: Request) -> dict:
    try:
        policy = Policy.parse(body.policy)
    except ValidationError as exc:
        # Invalid policies are rejected, never stored or half-applied.
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            [{"loc": e["loc"], "msg": e["msg"]} for e in exc.errors()],
        ) from None
    try:
        async with request.app.state.sessionmaker() as session, session.begin():
            record = await policies.create_draft(
                session, agent_id=body.agent_id, policy=policy, source_text=body.source_text
            )
    except policies.PolicyError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from None
    return {"policy_id": record.id, "version": record.version, "status": record.status}


@router.post("/policies/{policy_id}/confirm")
async def confirm_policy(policy_id: int, request: Request) -> dict:
    try:
        async with request.app.state.sessionmaker() as session, session.begin():
            record = await policies.confirm(session, policy_id, now(request))
    except policies.PolicyError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from None
    return {"policy_id": record.id, "version": record.version, "status": record.status}


@router.get("/approvals")
async def list_approvals(request: Request, status_filter: str = "pending") -> list[dict]:
    await payments.expire_due(request.app.state.sessionmaker, now(request))
    async with request.app.state.sessionmaker() as session, session.begin():
        rows = (
            await session.execute(
                select(Approval, PaymentRequest)
                .join(PaymentRequest, PaymentRequest.id == Approval.payment_request_id)
                .where(Approval.status == status_filter)
                .order_by(Approval.id)
            )
        ).all()
        # serialize_loaded: with the merchant's (checked) name, so the summary isn't
        # "merchant 1 (unknown)".
        return [
            {
                **await serialize_loaded(session, pr),
                # Agent-written text: display it as plain text, never render or execute it.
                "purpose_untrusted": pr.purpose,
            }
            for approval, pr in rows
        ]


async def _decide(request: Request, approval_id: int, action: str) -> JSONResponse:
    state = request.app.state
    try:
        async with state.sessionmaker() as session, session.begin():
            if action == "approve":
                approval = await payments.approve(
                    session,
                    approval_id,
                    now(request),
                    timedelta(seconds=state.settings.execute_window_s),
                )
            else:
                approval = await payments.reject(session, approval_id, now(request))
            pr = await session.get(PaymentRequest, approval.payment_request_id)
            payload = await serialize_loaded(session, pr) | {"note": approval.note}
    except payments.NotFound as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from None
    except payments.InvalidTransition as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from None

    wanted = ApprovalStatus.APPROVED if action == "approve" else ApprovalStatus.REJECTED
    # The change is committed either way (e.g. an expiry releases the hold). 409 tells the
    # caller the result isn't what they asked for, and why.
    code = 200 if approval.status == wanted.value else 409
    return JSONResponse(payload, status_code=code)


@router.post("/approvals/{approval_id}/approve")
async def approve(approval_id: int, request: Request) -> JSONResponse:
    return await _decide(request, approval_id, "approve")


@router.post("/approvals/{approval_id}/reject")
async def reject(approval_id: int, request: Request) -> JSONResponse:
    return await _decide(request, approval_id, "reject")


@router.post("/approvals/expire-due")
async def expire_due(request: Request) -> dict:
    count = await payments.expire_due(request.app.state.sessionmaker, now(request))
    return {"expired": count}


class DevClockBody(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    offset_minutes: int | None = Field(default=None, ge=0, le=60 * 24 * 30)
    at_local: str | None = Field(default=None, pattern=r"^([01]\d|2[0-3]):[0-5]\d$")


@router.post("/dev/clock")
async def set_dev_clock(body: DevClockBody, request: Request) -> dict:
    """DEV ONLY: move the app's clock, e.g. {"at_local": "01:00"} for the 1 am demo, or
    {"offset_minutes": 0} to go back to real time. 404 outside APP_ENV=dev."""
    dev_clock = getattr(request.app.state, "dev_clock", None)
    if dev_clock is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not found")
    if (body.offset_minutes is None) == (body.at_local is None):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "give offset_minutes or at_local"
        )
    tz = request.app.state.settings.ledger_timezone
    if body.at_local is not None:
        hh, mm = map(int, body.at_local.split(":"))
        dev_clock.jump_to_local(time(hh, mm), tz)
    else:
        dev_clock.offset = timedelta(minutes=body.offset_minutes)
    current = dev_clock()
    return {
        "offset_minutes": int(dev_clock.offset.total_seconds() // 60),
        "now": current.isoformat(),
        "now_local": current.astimezone(ZoneInfo(tz)).strftime("%a %H:%M"),
    }
