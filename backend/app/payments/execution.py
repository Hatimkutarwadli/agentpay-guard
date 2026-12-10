"""Payment execution state machine: authorized → executing → settled | failed.

    authorized ──start()──▶ executing ──(rail says succeeded)──▶ settled   Dr agent_spend / Cr held
                                  └────(rail says failed)───────▶ failed    Dr wallet / Cr held

`settled` and `failed` are final. The rail's answer can arrive three ways: a webhook, the
reconciler asking the rail, or the rail's direct reply. All three go through
`apply_rail_status`, which is safe to call any number of times, in any order:

  * duplicate outcome (succeeded twice)            → no change
  * late "processing" after the final outcome       → no change
  * contradiction (failed after settled, a different amount, a different rail, a final
    outcome without an amount) → ANOMALY: recorded, never applied. Money is never moved on
    a contradiction; a human looks at it.

The ledger entries use fixed idempotency keys (`pr:{id}:settle`, `pr:{id}:release`), so
neither can be posted twice. But they are two DIFFERENT keys: the ledger alone would not stop
one payment being both settled and released. That guarantee comes only from the state check
below, done under the row lock. (A code review caught an earlier comment that overclaimed it.)

Lock order, as everywhere: agent advisory lock → row locks → ledger lock.
"""

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.ledger import service as ledger
from app.payments.models import (
    AttemptStatus,
    PaymentAttempt,
    PaymentRequest,
    RequestState,
    WebhookEvent,
    WebhookOutcome,
)
from app.payments.service import begin_execution, lock_agent
from app.rails.base import TERMINAL, RailPayment, RailStatus
from app.rails.base import WebhookEvent as RailWebhookEvent

FINAL = {RequestState.SETTLED.value, RequestState.FAILED.value}


def attempt_key(payment_request_id: int) -> str:
    # One attempt per request, so one key. Every retry of the rail call reuses it, which is
    # what makes "we timed out, did it go through?" safe to answer by simply asking again.
    return f"pr:{payment_request_id}:attempt"


async def start(
    session: AsyncSession, payment_request_id: int, rail: str, now: datetime
) -> PaymentAttempt | None:
    """authorized → executing, and write the attempt row, in the caller's transaction.

    Returns the attempt, or None if the request can't execute (e.g. its approval window
    passed: begin_execution expired it and released the hold). Commit BEFORE calling the
    rail: if we crash after the call, the committed attempt tells the reconciler to check.
    """
    pr = await begin_execution(session, payment_request_id, now)
    if pr.state != RequestState.EXECUTING.value:
        return None
    attempt = PaymentAttempt(
        payment_request_id=pr.id,
        rail=rail,
        idempotency_key=attempt_key(pr.id),
        status=AttemptStatus.CREATED.value,
        created_at=now,
        updated_at=now,
    )
    session.add(attempt)
    await session.flush()
    return attempt


async def _lock(
    session: AsyncSession, payment_request_id: int
) -> tuple[PaymentRequest | None, PaymentAttempt | None]:
    pr = await session.get(PaymentRequest, payment_request_id)
    if pr is None:
        return None, None
    await lock_agent(session, pr.agent_id)
    pr = await session.get(
        PaymentRequest, payment_request_id, with_for_update=True, populate_existing=True
    )
    attempt = await session.scalar(
        select(PaymentAttempt)
        .where(PaymentAttempt.payment_request_id == payment_request_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return pr, attempt


async def record_submitted(
    session: AsyncSession, payment_request_id: int, result: RailPayment, now: datetime
) -> tuple[WebhookOutcome, str]:
    """The rail accepted the call. Save its reference; if it already has the final answer,
    apply it. Never moves a final state backwards (a fast webhook may have won the race)."""
    pr, attempt = await _lock(session, payment_request_id)
    if attempt.provider_ref is None:
        attempt.provider_ref = result.provider_ref
    if attempt.status == AttemptStatus.CREATED.value:
        attempt.status = AttemptStatus.SUBMITTED.value
        attempt.submitted_at = now
    attempt.last_error = None
    attempt.updated_at = now
    await session.flush()
    if result.status in TERMINAL:
        return await _apply_locked(
            session,
            pr,
            attempt,
            attempt.rail,
            result.status,
            result.provider_ref,
            result.amount_paise,
            result.failure_reason,
            now,
        )
    return WebhookOutcome.APPLIED, "submitted to the rail"


async def record_rail_error(
    session: AsyncSession, payment_request_id: int, error: str, now: datetime
) -> None:
    """The call failed or timed out. We DON'T know whether the rail made the payment, so we
    change nothing except the note; the reconciler will ask the rail later."""
    _, attempt = await _lock(session, payment_request_id)
    attempt.last_error = error[:500]
    attempt.updated_at = now
    await session.flush()


async def apply_rail_status(
    session: AsyncSession,
    payment_request_id: int,
    status: RailStatus,
    *,
    rail: str,
    provider_ref: str | None,
    amount_paise: int | None,
    failure_reason: str | None,
    now: datetime,
) -> tuple[WebhookOutcome, str]:
    pr, attempt = await _lock(session, payment_request_id)
    if pr is None:
        return WebhookOutcome.UNKNOWN_PAYMENT, f"no payment request {payment_request_id}"
    return await _apply_locked(
        session, pr, attempt, rail, status, provider_ref, amount_paise, failure_reason, now
    )


async def _apply_locked(
    session: AsyncSession,
    pr: PaymentRequest,
    attempt: PaymentAttempt | None,
    rail: str,
    status: RailStatus,
    provider_ref: str | None,
    amount_paise: int | None,
    failure_reason: str | None,
    now: datetime,
) -> tuple[WebhookOutcome, str]:
    if attempt is None:
        # We never started this payment, so no rail should be reporting on it.
        return WebhookOutcome.ANOMALY, f"payment request {pr.id} was never executed ({pr.state})"
    if rail != attempt.rail:
        # E.g. a "failed" for a Razorpay payout arriving on the simulated rail's endpoint.
        # Applying it would release a hold for money that is really leaving: a double spend.
        return WebhookOutcome.ANOMALY, f"payment was sent via {attempt.rail}, not {rail}"
    if status is not RailStatus.PROCESSING and amount_paise is None:
        return WebhookOutcome.ANOMALY, "final outcome without an amount"
    if amount_paise is not None and amount_paise != pr.amount_paise:
        return (
            WebhookOutcome.ANOMALY,
            f"amount mismatch: rail says {amount_paise}, we sent {pr.amount_paise}",
        )
    if provider_ref and attempt.provider_ref and provider_ref != attempt.provider_ref:
        return (
            WebhookOutcome.ANOMALY,
            f"rail reference mismatch: {provider_ref} != {attempt.provider_ref}",
        )
    if provider_ref and attempt.provider_ref is None:
        # The webhook beat the rail's own reply to us; that's fine, we matched it by reference.
        attempt.provider_ref = provider_ref

    if status is RailStatus.PROCESSING:
        if (
            pr.state == RequestState.EXECUTING.value
            and attempt.status == AttemptStatus.CREATED.value
        ):
            attempt.status = AttemptStatus.SUBMITTED.value
            attempt.submitted_at = attempt.submitted_at or now
            attempt.updated_at = now
            await session.flush()
            return WebhookOutcome.APPLIED, "rail is processing"
        return WebhookOutcome.NO_CHANGE, f"'processing' ignored: payment is {pr.state}"

    target = RequestState.SETTLED if status is RailStatus.SUCCEEDED else RequestState.FAILED
    if pr.state == target.value:
        return WebhookOutcome.NO_CHANGE, f"already {pr.state}"
    if pr.state in FINAL:
        return (
            WebhookOutcome.ANOMALY,
            f"conflicting outcome: payment is {pr.state}, rail now says {status.value}",
        )
    if pr.state != RequestState.EXECUTING.value:
        return WebhookOutcome.ANOMALY, f"payment is {pr.state}, not executing"

    if status is RailStatus.SUCCEEDED:
        await ledger.settle(
            session,
            user_id=pr.user_id,
            agent_code=str(pr.agent_id),
            amount_paise=pr.amount_paise,
            idempotency_key=f"pr:{pr.id}:settle",
            payment_request_id=pr.id,
        )
        attempt.status = AttemptStatus.SUCCEEDED.value
    else:
        await ledger.release(
            session,
            user_id=pr.user_id,
            amount_paise=pr.amount_paise,
            idempotency_key=f"pr:{pr.id}:release",
            payment_request_id=pr.id,
        )
        attempt.status = AttemptStatus.FAILED.value
        attempt.last_error = failure_reason or "failed (no reason given)"
    pr.state = target.value
    pr.updated_at = now
    attempt.updated_at = now
    await session.flush()
    return WebhookOutcome.APPLIED, f"payment {target.value}"


async def record_webhook(
    session: AsyncSession, rail: str, event: RailWebhookEvent, now: datetime
) -> tuple[WebhookOutcome | None, str]:
    """Store a verified webhook once, then apply it. Returns (None, ...) for a duplicate.

    INSERT ... ON CONFLICT DO NOTHING on UNIQUE(rail, event_id): if two copies arrive at the
    same moment, Postgres makes the second wait for the first to commit, then skips it.
    """
    inserted = await session.scalar(
        pg_insert(WebhookEvent)
        .values(
            rail=rail,
            event_id=event.event_id,
            event_type=event.event_type,
            payment_request_id=event.payment_request_id,
            payload=event.payload,
            received_at=now,
        )
        .on_conflict_do_nothing(constraint="uq_webhook_events_rail_event")
        .returning(WebhookEvent.id)
    )
    if inserted is None:
        return None, "duplicate event: already processed"

    if event.payment_request_id is None:
        outcome, note = WebhookOutcome.UNKNOWN_PAYMENT, "reference is not one of ours"
    else:
        outcome, note = await apply_rail_status(
            session,
            event.payment_request_id,
            event.status,
            rail=rail,
            provider_ref=event.provider_ref,
            amount_paise=event.amount_paise,
            failure_reason=event.failure_reason,
            now=now,
        )
    row = await session.get(WebhookEvent, inserted)
    row.outcome = outcome.value
    row.note = note
    await session.flush()
    return outcome, note
