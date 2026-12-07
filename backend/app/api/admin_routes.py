"""Owner-side endpoints (X-Admin-Key). The dashboard (Phase 6) will call these."""

from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select

from app.agents import service as agents
from app.agents.tokens import ALL_SCOPES
from app.api.agent_routes import serialize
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
    async with request.app.state.sessionmaker() as session, session.begin():
        await payments.expire_due(session, now(request))
        rows = (
            await session.execute(
                select(Approval, PaymentRequest)
                .join(PaymentRequest, PaymentRequest.id == Approval.payment_request_id)
                .where(Approval.status == status_filter)
                .order_by(Approval.id)
            )
        ).all()
        return [
            {
                **serialize(pr, approval),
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
            payload = serialize(pr, approval) | {"note": approval.note}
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
    async with request.app.state.sessionmaker() as session, session.begin():
        count = await payments.expire_due(session, now(request))
    return {"expired": count}
