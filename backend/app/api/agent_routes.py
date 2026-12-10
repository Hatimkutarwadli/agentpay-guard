"""Endpoints agents call (with a bearer token). The MCP server (Phase 4) wraps these."""

from datetime import timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from app.agents.service import AuthenticatedAgent
from app.agents.tokens import Scope
from app.api.deps import now, require_agent
from app.payments import service as payments
from app.payments.models import Approval, PaymentAttempt, PaymentRequest
from app.ratelimit import RateLimiterUnavailable

router = APIRouter(prefix="/v1", tags=["agent"])

# Each endpoint needs a specific scope; a token without it gets 403.
Requester = Annotated[AuthenticatedAgent, Depends(require_agent(Scope.PAYMENTS_REQUEST))]
Reader = Annotated[AuthenticatedAgent, Depends(require_agent(Scope.PAYMENTS_READ))]
LimitsReader = Annotated[AuthenticatedAgent, Depends(require_agent(Scope.LIMITS_READ))]


class PaymentRequestBody(BaseModel):
    # strict: 120.0, "120" and true are rejected for amounts (422), never coerced.
    model_config = ConfigDict(strict=True, extra="forbid")

    merchant_id: int = Field(gt=0)
    amount_paise: int = Field(gt=0, le=10**12)
    purpose: str = Field(max_length=500)  # untrusted; stored, never evaluated
    idempotency_key: str = Field(min_length=1, max_length=200)


def serialize(
    pr: PaymentRequest,
    approval: Approval | None,
    replayed: bool = False,
    attempt: PaymentAttempt | None = None,
) -> dict:
    return {
        "payment_request_id": pr.id,
        "merchant_id": pr.merchant_id,
        "amount_paise": pr.amount_paise,
        "decision": pr.decision,
        "state": pr.state,
        "reasons": pr.decision_reasons,
        "approval": None
        if approval is None
        else {
            "id": approval.id,
            "status": approval.status,
            "expires_at": approval.expires_at.isoformat(),
            "execute_before": approval.execute_before.isoformat()
            if approval.execute_before
            else None,
        },
        "execution": None
        if attempt is None
        else {
            "rail": attempt.rail,
            "status": attempt.status,
            "provider_ref": attempt.provider_ref,
            "failure_reason": attempt.last_error if attempt.status == "failed" else None,
        },
        "replayed": replayed,
        "created_at": pr.created_at.isoformat(),
        "updated_at": pr.updated_at.isoformat(),
    }


@router.post("/payment-requests")
async def create_payment_request(
    body: PaymentRequestBody,
    request: Request,
    agent: Requester,
) -> JSONResponse:
    state = request.app.state
    current = now(request)

    try:
        rate = await state.rate_limiter.hit(agent.id, current.timestamp())
    except RateLimiterUnavailable:
        # Fail closed: no rate limiting available → no payments.
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "rate limiter unavailable; try again later"
        ) from None
    if not rate.allowed:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            f"rate limit of {rate.limit} requests per minute exceeded",
            headers={"Retry-After": str(rate.retry_after_s)},
        )

    inp = payments.RequestInput(
        body.merchant_id, body.amount_paise, body.purpose, body.idempotency_key
    )
    try:
        async with state.sessionmaker() as session, session.begin():
            result = await payments.submit(
                session,
                agent=agent,
                inp=inp,
                now=current,
                approval_ttl=timedelta(seconds=state.settings.approval_ttl_s),
            )
            payload = serialize(result.request, result.approval, result.replayed)
    except payments.IdempotencyConflict as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from None

    return JSONResponse(payload, status_code=200 if result.replayed else 201)


@router.get("/payment-requests/{payment_request_id}")
async def get_payment_request(
    payment_request_id: int,
    request: Request,
    agent: Reader,
) -> dict:
    async with request.app.state.sessionmaker() as session, session.begin():
        await payments.expire_if_due(session, payment_request_id, now(request))
        pr = await session.get(PaymentRequest, payment_request_id)
        # Another agent's request looks exactly like a missing one: no information leak.
        if pr is None or pr.agent_id != agent.id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "payment request not found")
        approval = await session.scalar(
            select(Approval).where(Approval.payment_request_id == pr.id)
        )
        attempt = await session.scalar(
            select(PaymentAttempt).where(PaymentAttempt.payment_request_id == pr.id)
        )
        return serialize(pr, approval, attempt=attempt)


@router.get("/limits")
async def get_limits(
    request: Request,
    agent: LimitsReader,
) -> dict:
    async with request.app.state.sessionmaker() as session:
        summary = await payments.remaining_budget(session, agent.id, now(request))
    if summary is None:
        return {"active_policy": False, "message": "no active policy: every payment is blocked"}
    return {"active_policy": True, **summary}
