"""The background worker: executes authorized payments and reconciles stuck ones.

The job queue is the payment_requests table itself (state = 'authorized'), not Redis: a
payment that's committed as authorized can't be "lost from the queue", because there is no
separate queue to fall out of sync with.

One payment, three short steps, and the rail call is never inside a DB transaction:

  tx 1   claim a row (FOR UPDATE SKIP LOCKED) → authorized → executing + attempt row   COMMIT
  ----   call the rail with idempotency key pr:{id}:attempt (may be slow, may fail)
  tx 2   save the rail's reference (or the error)                                     COMMIT

If we crash between tx 1 and tx 2, the attempt is left "created"/quiet. The reconciler finds
attempts that have been quiet longer than `quiet_for`, asks the rail what happened, and
either applies the answer or re-sends the call with the SAME key (the rail dedupes, so that
can't create a second payment).

Robustness rules (from the Phase 3 code review):
  * every payment is handled in its own try/except: one "poison" payment is logged and
    skipped, it never stops the others;
  * the clock is read again for every payment, never once per batch (a batch can take
    minutes if the rail is slow, and approval deadlines are checked against this time).
"""

import asyncio
import logging
from collections.abc import Callable
from datetime import datetime, timedelta

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.payments import execution
from app.payments import service as payments
from app.payments.models import (
    AttemptStatus,
    PaymentAttempt,
    PaymentRequest,
    RequestState,
    WebhookOutcome,
)
from app.rails.base import TERMINAL, Rail, RailError, reference_for

log = logging.getLogger(__name__)

Sessionmaker = async_sessionmaker[AsyncSession]
Clock = Callable[[], datetime]


async def _claim_and_start(
    sm: Sessionmaker, rail: Rail, now: datetime, skip: set[int]
) -> tuple[str, int | None, PaymentRequest | None]:
    """Returns (status, payment_request_id, pr). status: started | skipped | busy | empty."""
    async with sm() as s, s.begin():
        query = (
            select(PaymentRequest.id, PaymentRequest.agent_id)
            .where(PaymentRequest.state == RequestState.AUTHORIZED.value)
            .order_by(PaymentRequest.id)
            .limit(1)
            # SKIP LOCKED: rows another worker is claiming right now are skipped, not
            # waited for. Two workers never take the same payment.
            .with_for_update(skip_locked=True)
        )
        if skip:
            query = query.where(PaymentRequest.id.notin_(skip))
        row = (await s.execute(query)).first()
        if row is None:
            return "empty", None, None
        # We already hold the row lock, and everyone else takes the agent lock FIRST. Waiting
        # for the agent lock here could deadlock, so only *try* it: if it's busy, skip this
        # payment for now (the next tick retries it). try-lock never waits → no deadlock.
        got = await s.scalar(
            text("SELECT pg_try_advisory_xact_lock(:ns, :id)"),
            {"ns": payments.AGENT_LOCK_NS, "id": row.agent_id},
        )
        if not got:
            return "busy", row.id, None
        attempt = await execution.start(s, row.id, rail.name, now)
        if attempt is None:
            # e.g. approval window passed, or the agent was revoked: expired/rejected + released
            return "skipped", row.id, None
        return "started", row.id, await s.get(PaymentRequest, row.id)


async def _call_rail(sm: Sessionmaker, rail: Rail, pr: PaymentRequest, clock: Clock) -> None:
    try:
        result = await rail.create_payment(
            reference=reference_for(pr.id),
            amount_paise=pr.amount_paise,
            merchant_id=pr.merchant_id,
            idempotency_key=execution.attempt_key(pr.id),
        )
    except RailError as exc:
        async with sm() as s, s.begin():
            await execution.record_rail_error(s, pr.id, str(exc), clock())
        return
    async with sm() as s, s.begin():
        await execution.record_submitted(s, pr.id, result, clock())


async def execute_authorized(sm: Sessionmaker, rail: Rail, clock: Clock, limit: int = 20) -> int:
    """Start up to `limit` authorized payments. Returns how many were sent to the rail."""
    sent = 0
    skip: set[int] = set()
    for _ in range(limit):
        pr_id = None
        try:
            status, pr_id, pr = await _claim_and_start(sm, rail, clock(), skip)
            if status == "empty":
                break
            if status == "started":
                await _call_rail(sm, rail, pr, clock)
                sent += 1
            else:
                skip.add(pr_id)  # busy or skipped: move on to the next payment
        except Exception:
            # A poison payment must not stop everyone else. If the claim itself committed
            # (row is executing), the reconciler picks it up later.
            log.exception("executing payment request %s failed", pr_id)
            if pr_id is None:
                break  # couldn't even claim: likely the DB is down; try again next tick
            skip.add(pr_id)
    return sent


async def _reconcile_one(
    sm: Sessionmaker, rail: Rail, pr_id: int, amount: int, merchant_id: int, clock: Clock
) -> bool:
    ref, key = reference_for(pr_id), execution.attempt_key(pr_id)
    try:
        found = await rail.get_payment(reference=ref, idempotency_key=key)
        if found is None:
            # The rail never got our call (we crashed, or the request was lost). Send it
            # again with the same key: if it did arrive after all, the rail dedupes.
            found = await rail.create_payment(
                reference=ref, amount_paise=amount, merchant_id=merchant_id, idempotency_key=key
            )
    except RailError as exc:
        async with sm() as s, s.begin():
            await execution.record_rail_error(s, pr_id, str(exc), clock())
        return False

    async with sm() as s, s.begin():
        if found.status not in TERMINAL:
            await execution.record_submitted(s, pr_id, found, clock())  # still processing
            return False
        outcome, note = await execution.apply_rail_status(
            s,
            pr_id,
            found.status,
            rail=rail.name,
            provider_ref=found.provider_ref,
            amount_paise=found.amount_paise,
            failure_reason=found.failure_reason,
            now=clock(),
        )
    if outcome is WebhookOutcome.ANOMALY:
        # Nothing moved. Note it on the attempt (which also resets its quiet timer, so we
        # don't re-ask the rail on every pass) and leave it for a human.
        log.warning("payment request %s needs review: %s", pr_id, note)
        async with sm() as s, s.begin():
            await execution.record_rail_error(s, pr_id, f"needs review: {note}", clock())
    return outcome is WebhookOutcome.APPLIED


async def reconcile(sm: Sessionmaker, rail: Rail, clock: Clock, quiet_for: timedelta) -> int:
    """Ask the rail about payments that have been executing quietly for too long.
    Returns how many were resolved (settled or failed)."""
    async with sm() as s:
        stuck = (
            await s.execute(
                select(
                    PaymentAttempt.payment_request_id,
                    PaymentRequest.amount_paise,
                    PaymentRequest.merchant_id,
                )
                .join(PaymentRequest, PaymentRequest.id == PaymentAttempt.payment_request_id)
                .where(
                    PaymentRequest.state == RequestState.EXECUTING.value,
                    PaymentAttempt.rail == rail.name,
                    PaymentAttempt.status.in_(
                        [AttemptStatus.CREATED.value, AttemptStatus.SUBMITTED.value]
                    ),
                    PaymentAttempt.updated_at <= clock() - quiet_for,
                )
                .order_by(PaymentAttempt.payment_request_id)
            )
        ).all()

    resolved = 0
    for pr_id, amount, merchant_id in stuck:
        try:
            resolved += await _reconcile_one(sm, rail, pr_id, amount, merchant_id, clock)
        except Exception:
            log.exception("reconciling payment request %s failed", pr_id)
    return resolved


async def worker_loop(
    sm: Sessionmaker,
    rail: Rail,
    clock: Clock,
    *,
    poll_s: float,
    reconcile_after: timedelta,
) -> None:
    """Runs inside the API process until cancelled. Each job has its own try, so a failure in
    one (logged) never stops the others; a dead worker would stop all payments."""
    ticks = 0
    while True:
        jobs = [lambda: execute_authorized(sm, rail, clock)]
        if ticks % 20 == 0:  # every ~10 s at the default poll interval
            jobs += [
                lambda: reconcile(sm, rail, clock, reconcile_after),
                lambda: payments.expire_due(sm, clock()),
            ]
        for job in jobs:
            try:
                await job()
            except Exception:
                log.exception("payment worker job failed")
        ticks += 1
        await asyncio.sleep(poll_s)
