"""POST /admin/explain: the Explainer (Phase 7), for the owner.

Read-only: it answers a question with citations, or refuses. It can't approve, block or change
anything, and nothing it says is used by any other part of the system.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field

from app.api.deps import require_admin
from app.compiler.llm import LLMUnavailable
from app.explainer.service import MAX_QUESTION_CHARS, InvalidQuestion, PaymentContext, explain
from app.merchants import Merchant, display_category, display_name
from app.payments.models import PaymentRequest

router = APIRouter(prefix="/admin", tags=["explainer"], dependencies=[Depends(require_admin)])


class ExplainBody(BaseModel):
    question: Annotated[str, Field(min_length=1, max_length=MAX_QUESTION_CHARS)]
    payment_request_id: int | None = None


async def _payment_context(session, pr_id: int) -> PaymentContext:
    pr = await session.get(PaymentRequest, pr_id)
    if pr is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"payment request {pr_id} not found")
    merchant = await session.get(Merchant, pr.merchant_id)
    # Deliberately no `pr.purpose`: the agent's text never reaches the explainer.
    return PaymentContext(
        id=pr.id,
        amount_paise=pr.amount_paise,
        merchant_name=display_name(merchant.id, merchant.name) if merchant else None,
        merchant_category=display_category(merchant.category) if merchant else None,
        decision=pr.decision,
        state=pr.state,
        reasons=list(pr.decision_reasons or []),
    )


@router.post("/explain")
async def explain_endpoint(body: ExplainBody, request: Request) -> dict:
    llm, embedder = request.app.state.llm, request.app.state.embedder
    if llm is None or embedder is None:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "the explainer is not configured (GEMINI_API_KEY)"
        )
    async with request.app.state.sessionmaker() as session:
        payment = None
        if body.payment_request_id is not None:
            payment = await _payment_context(session, body.payment_request_id)
        try:
            result = await explain(
                session,
                llm,
                embedder,
                body.question,
                payment,
                min_similarity=request.app.state.settings.explainer_min_similarity,
            )
        except InvalidQuestion as exc:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from None
        except LLMUnavailable as exc:
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc)) from None
    return result.to_json()
