"""Payment requests: decide + hold atomically, and the approval state machine.

Request flow (one transaction):
    1. take the per-agent lock     → this agent's requests are decided one at a time
    2. idempotency check           → same key + same request = same answer; different = conflict
    3. read usage from the ledger  → holds − releases for this agent in the current period
    4. evaluate the policy (pure)  → allow / needs_approval / block
    5. record the request, and for allow / needs_approval place the hold in the ledger

Because 3–5 happen under the lock, two concurrent requests can never both see the same
"remaining budget". The second one sees the first one's hold.

Approval states:
    pending ──approve──▶ approved ──begin_execution──▶ consumed
       │                    │
       ├──reject──▶ rejected   └──(not used before execute_before)──▶ expired
       └──(no decision before expires_at)──▶ expired
Every path that ends without paying releases the hold, so the money comes back.

Lock order is always: per-agent advisory lock → row locks → ledger lock. Taking locks in
the same order everywhere is what prevents deadlocks.

Outcomes that change state (expired, rejected by the re-check) are *returned*, not raised.
The caller's `async with session.begin()` rolls back on any exception, and raising would
silently undo the hold release we just wrote. Exceptions are only for "nothing changed"
cases (not found, invalid transition).
"""

import hashlib
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import case, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.models import Agent
from app.agents.service import is_active
from app.ledger import service as ledger
from app.ledger.domain import canonical_json
from app.ledger.models import JournalEntry, Posting
from app.merchants import Merchant
from app.payments.models import Approval, ApprovalStatus, PaymentRequest, RequestState
from app.policy.engine import (
    SPLIT_WINDOW,
    Decision,
    Evaluation,
    MerchantFacts,
    Reason,
    RequestFacts,
    evaluate,
)
from app.policy.model import Policy
from app.policy.periods import period_bounds
from app.policy.service import active_policy

# Namespace for per-agent advisory locks: pg_advisory_xact_lock(AGENT_LOCK_NS, agent_id).
# The two-integer form lives in a separate key space from the ledger's single-bigint lock.
AGENT_LOCK_NS = 0x41474E54 & 0x7FFFFFFF  # "AGNT"


class PaymentError(Exception):
    pass


class IdempotencyConflict(PaymentError):
    """Same idempotency key, different request → HTTP 409."""


class NotFound(PaymentError):
    pass


class InvalidTransition(PaymentError):
    """E.g. approving something already rejected."""


class NotExecutable(PaymentError):
    pass


@dataclass(frozen=True)
class RequestInput:
    merchant_id: int
    amount_paise: int
    purpose: str  # untrusted; stored, never evaluated
    idempotency_key: str


@dataclass(frozen=True)
class SubmitResult:
    request: PaymentRequest
    approval: Approval | None
    replayed: bool


def request_hash(inp: RequestInput) -> str:
    # The purpose is part of "what was asked", so reusing a key with a different purpose is
    # a conflict too. It is still never used to *decide* anything.
    payload = {
        "merchant_id": inp.merchant_id,
        "amount_paise": inp.amount_paise,
        "purpose": inp.purpose,
    }
    return hashlib.sha256(canonical_json(payload).encode()).hexdigest()


async def lock_agent(session: AsyncSession, agent_id: int) -> None:
    await session.execute(
        text("SELECT pg_advisory_xact_lock(:ns, :id)"), {"ns": AGENT_LOCK_NS, "id": agent_id}
    )


async def usage_in_period(
    session: AsyncSession,
    agent_id: int,
    start: datetime,
    end: datetime | None,
    merchant_id: int | None = None,
    exclude_request_id: int | None = None,
) -> int:
    """Money this agent has used in [start, end): holds minus releases, from the ledger.

    A settle moves money from 'held' to 'spent' but doesn't change the total used, so
    holds − releases = active holds + settled spend. Requests count in the period they
    were *made* in. `end=None` means no upper bound; `merchant_id` narrows it to one merchant
    (the split-payment rule); `exclude_request_id` leaves one request out (the approval
    re-check, so a request's own hold isn't counted against itself).
    """
    signed = case(
        (JournalEntry.kind == "hold", Posting.amount_paise),
        (JournalEntry.kind == "release", -Posting.amount_paise),
        else_=0,
    )
    query = (
        select(func.coalesce(func.sum(signed), 0))
        .select_from(JournalEntry)
        .join(PaymentRequest, PaymentRequest.id == JournalEntry.payment_request_id)
        .join(Posting, Posting.journal_entry_id == JournalEntry.id)
        .where(
            PaymentRequest.agent_id == agent_id,
            PaymentRequest.created_at >= start,
            Posting.direction == "debit",  # each hold/release has exactly one debit line
        )
    )
    if end is not None:
        query = query.where(PaymentRequest.created_at < end)
    if exclude_request_id is not None:
        query = query.where(PaymentRequest.id != exclude_request_id)
    if merchant_id is not None:
        query = query.where(PaymentRequest.merchant_id == merchant_id)
    return int(await session.scalar(query))


async def _merchant_facts(session: AsyncSession, merchant_id: int) -> MerchantFacts | None:
    m = await session.get(Merchant, merchant_id)
    return None if m is None else MerchantFacts(m.id, m.category, m.verified)


async def _evaluate(
    session: AsyncSession,
    agent_id: int,
    policy: Policy,
    merchant_id: int,
    amount: int,
    now: datetime,
    exclude_request_id: int | None = None,
) -> Evaluation:
    usage = 0
    if policy.budget is not None:
        start, end = period_bounds(now, policy.budget.period, policy.timezone)
        usage = await usage_in_period(
            session, agent_id, start, end, exclude_request_id=exclude_request_id
        )
    # Same merchant, last 15 minutes up to now (split-payment rule). `end=now` so requests
    # stamped in the future (a dev clock moved back) never count as "recent".
    recent = 0
    if policy.approval_threshold_paise is not None:
        recent = await usage_in_period(
            session,
            agent_id,
            now - SPLIT_WINDOW,
            now + timedelta(microseconds=1),
            merchant_id=merchant_id,
            exclude_request_id=exclude_request_id,
        )
    merchant = await _merchant_facts(session, merchant_id)
    return evaluate(policy, RequestFacts(merchant_id, amount), merchant, usage, now, recent)


def _blocked(rule: str, detail: str) -> Evaluation:
    return Evaluation(Decision.BLOCK, (Reason(rule, Decision.BLOCK, detail),))


async def submit(
    session: AsyncSession,
    *,
    agent: Agent,
    inp: RequestInput,
    now: datetime,
    approval_ttl: timedelta,
) -> SubmitResult:
    """Decide a payment request and, if allowed or pending, hold the money. Doesn't commit."""
    req_hash = request_hash(inp)
    await lock_agent(session, agent.id)

    existing = await session.scalar(
        select(PaymentRequest).where(
            PaymentRequest.agent_id == agent.id,
            PaymentRequest.idempotency_key == inp.idempotency_key,
        )
    )
    if existing is not None:
        if existing.request_hash != req_hash:
            raise IdempotencyConflict(
                f"idempotency key {inp.idempotency_key!r} was already used for a different request"
            )
        approval = await session.scalar(
            select(Approval).where(Approval.payment_request_id == existing.id)
        )
        return SubmitResult(existing, approval, replayed=True)

    found = await active_policy(session, agent.id)
    if found is None:
        policy_id, evaluation = None, _blocked("policy.missing", "this agent has no active policy")
    else:
        policy_id, policy = found
        evaluation = await _evaluate(
            session, agent.id, policy, inp.merchant_id, inp.amount_paise, now
        )

    state = {
        Decision.ALLOW: RequestState.AUTHORIZED,
        Decision.NEEDS_APPROVAL: RequestState.PENDING_APPROVAL,
        Decision.BLOCK: RequestState.BLOCKED,
    }[evaluation.decision]
    pr = PaymentRequest(
        agent_id=agent.id,
        user_id=agent.user_id,
        merchant_id=inp.merchant_id,
        amount_paise=inp.amount_paise,
        purpose=inp.purpose,
        idempotency_key=inp.idempotency_key,
        request_hash=req_hash,
        policy_id=policy_id,
        decision=evaluation.decision.value,
        decision_reasons=evaluation.reasons_json(),
        state=state.value,
        created_at=now,
        updated_at=now,
    )
    session.add(pr)
    await session.flush()

    approval = None
    if evaluation.decision is not Decision.BLOCK:
        try:
            await ledger.hold(
                session,
                user_id=agent.user_id,
                amount_paise=inp.amount_paise,
                idempotency_key=f"pr:{pr.id}:hold",
                payment_request_id=pr.id,
            )
        except ledger.InsufficientFunds:
            # The policy allowed it, but the wallet itself doesn't have the money.
            # Fixed text: the ledger's message has the account code and exact balance, which
            # an agent (and so the LLM) has no need to see.
            insufficient = Reason(
                "wallet.insufficient_funds", Decision.BLOCK, "the wallet doesn't have enough money"
            )
            pr.decision = Decision.BLOCK.value
            pr.decision_reasons = [*evaluation.reasons_json(), insufficient.to_json()]
            pr.state = RequestState.BLOCKED.value
            await session.flush()
            return SubmitResult(pr, None, replayed=False)

        if evaluation.decision is Decision.NEEDS_APPROVAL:
            approval = Approval(
                payment_request_id=pr.id,
                status=ApprovalStatus.PENDING.value,
                expires_at=now + approval_ttl,
            )
            session.add(approval)
            await session.flush()
    return SubmitResult(pr, approval, replayed=False)


# --- Approval state machine ----------------------------------------------------------------


async def _release_hold(session: AsyncSession, pr: PaymentRequest) -> None:
    await ledger.release(
        session,
        user_id=pr.user_id,
        amount_paise=pr.amount_paise,
        idempotency_key=f"pr:{pr.id}:release",
        payment_request_id=pr.id,
    )


async def _load_for_update(
    session: AsyncSession, approval_id: int
) -> tuple[Approval, PaymentRequest]:
    # Read the approval once (no lock) to learn which agent it belongs to, take that
    # agent's lock first (lock order!), then lock the rows.
    approval = await session.get(Approval, approval_id)
    if approval is None:
        raise NotFound(f"approval {approval_id} not found")
    pr = await session.get(PaymentRequest, approval.payment_request_id)
    await lock_agent(session, pr.agent_id)
    approval = await session.get(
        Approval, approval_id, with_for_update=True, populate_existing=True
    )
    pr = await session.get(
        PaymentRequest, approval.payment_request_id, with_for_update=True, populate_existing=True
    )
    return approval, pr


async def _expire(
    session: AsyncSession, approval: Approval, pr: PaymentRequest, now: datetime, note: str
) -> None:
    approval.status = ApprovalStatus.EXPIRED.value
    approval.decided_by = "system"
    approval.decided_at = now
    approval.note = note
    pr.state = RequestState.EXPIRED.value
    pr.updated_at = now
    await _release_hold(session, pr)
    await session.flush()


async def approve(
    session: AsyncSession,
    approval_id: int,
    now: datetime,
    execute_window: timedelta,
    *,
    decided_by: str = "user",
    note: str | None = None,
) -> Approval:
    """The user (or, if they opted in, the Approval Predictor: `decided_by="model"`) approves.
    Re-runs the policy first, whoever approves. Doesn't commit.

    Returns the approval. Check `.status`:
      approved → go ahead;  expired → too late;  rejected → the re-check blocked it
      (reasons appended to the payment request's decision_reasons).
    """
    approval, pr = await _load_for_update(session, approval_id)

    if approval.status == ApprovalStatus.APPROVED.value:
        return approval  # double-click: harmless
    if approval.status == ApprovalStatus.PENDING.value and now >= approval.expires_at:
        await _expire(session, approval, pr, now, "not decided before expires_at")
        return approval
    if approval.status != ApprovalStatus.PENDING.value:
        raise InvalidTransition(f"approval {approval_id} is {approval.status}")

    # Re-check: things may have changed since the request was made.
    agent = await session.get(Agent, pr.agent_id)
    found = await active_policy(session, pr.agent_id)
    if not is_active(agent, now):
        evaluation = _blocked("agent.inactive", "the agent's token was revoked or has expired")
    elif found is None:
        evaluation = _blocked("policy.missing", "this agent no longer has an active policy")
    else:
        _, policy = found
        # Leave this request's own hold out of the usage, or it would count twice. Excluding
        # it by id (not subtracting its amount) stays right even when the request was made in
        # an earlier budget period or split window than `now`.
        evaluation = await _evaluate(
            session,
            pr.agent_id,
            policy,
            pr.merchant_id,
            pr.amount_paise,
            now,
            exclude_request_id=pr.id,
        )

    if evaluation.decision is Decision.BLOCK:
        approval.status = ApprovalStatus.REJECTED.value
        approval.decided_by = "system"
        approval.decided_at = now
        approval.note = "re-check at approval time failed"
        pr.state = RequestState.REJECTED.value
        pr.decision_reasons = [*pr.decision_reasons, *evaluation.reasons_json()]
        pr.updated_at = now
        await _release_hold(session, pr)
        await session.flush()
        return approval

    approval.status = ApprovalStatus.APPROVED.value
    approval.decided_by = decided_by
    approval.decided_at = now
    if note is not None:
        approval.note = note
    approval.execute_before = now + execute_window
    pr.state = RequestState.AUTHORIZED.value
    pr.updated_at = now
    await session.flush()
    return approval


async def reject(session: AsyncSession, approval_id: int, now: datetime) -> Approval:
    """The user rejects. Returns the approval (status rejected, or expired if too late)."""
    approval, pr = await _load_for_update(session, approval_id)
    if approval.status == ApprovalStatus.REJECTED.value:
        return approval
    if approval.status == ApprovalStatus.PENDING.value and now >= approval.expires_at:
        await _expire(session, approval, pr, now, "not decided before expires_at")
        return approval
    if approval.status != ApprovalStatus.PENDING.value:
        raise InvalidTransition(f"approval {approval_id} is {approval.status}")
    approval.status = ApprovalStatus.REJECTED.value
    approval.decided_by = "user"
    approval.decided_at = now
    pr.state = RequestState.REJECTED.value
    pr.updated_at = now
    await _release_hold(session, pr)
    await session.flush()
    return approval


async def expire_due(sm: async_sessionmaker[AsyncSession], now: datetime) -> int:
    """Sweeper: expire every pending approval past its deadline, and every approved one not
    used within its execution window. Returns how many were expired. Commits.

    One transaction PER approval. Expiring one releases its hold, which takes the ledger lock
    and keeps it until COMMIT. Going on to the next approval in the same transaction would mean
    taking an agent lock while holding the ledger lock: the reverse of the lock order, and a
    deadlock with any request for that agent (found in code review, Phase 3).
    """
    async with sm() as session:
        due = (
            await session.scalars(
                select(Approval.id)
                .where(
                    (
                        (Approval.status == ApprovalStatus.PENDING.value)
                        & (Approval.expires_at <= now)
                    )
                    | (
                        (Approval.status == ApprovalStatus.APPROVED.value)
                        & (Approval.execute_before <= now)
                    )
                )
                .order_by(Approval.id)
            )
        ).all()
    count = 0
    for approval_id in due:
        async with sm() as session, session.begin():
            approval, pr = await _load_for_update(session, approval_id)
            if not _is_due(approval, now):  # someone else got there first
                continue
            note = (
                "not decided before expires_at"
                if approval.status == ApprovalStatus.PENDING.value
                else "approved but not executed in time"
            )
            await _expire(session, approval, pr, now, note)
            count += 1
    return count


def _is_due(approval: Approval, now: datetime) -> bool:
    return (approval.status == ApprovalStatus.PENDING.value and now >= approval.expires_at) or (
        approval.status == ApprovalStatus.APPROVED.value
        and approval.execute_before is not None
        and now >= approval.execute_before
    )


async def expire_if_due(session: AsyncSession, payment_request_id: int, now: datetime) -> bool:
    """Lazy expiry: called when a request is read, so nobody ever sees a stale 'pending'
    that is really past its deadline. Returns True if it expired something."""
    approval = await session.scalar(
        select(Approval).where(Approval.payment_request_id == payment_request_id)
    )
    if approval is None or not _is_due(approval, now):
        return False
    approval, pr = await _load_for_update(session, approval.id)
    if not _is_due(approval, now):  # someone else got there first
        return False
    note = (
        "not decided before expires_at"
        if approval.status == ApprovalStatus.PENDING.value
        else "approved but not executed in time"
    )
    await _expire(session, approval, pr, now, note)
    return True


async def begin_execution(
    session: AsyncSession, payment_request_id: int, now: datetime
) -> PaymentRequest:
    """Gate before money leaves (Phase 3 calls this, then talks to the payment rail).

    Only an AUTHORIZED request can start. If it needed approval, the approval must be
    APPROVED and still inside its execution window. It's then CONSUMED, so it can't start
    twice. An approval used too late expires, its hold is released, and the request is
    returned with state EXPIRED. If the agent was revoked (or its token expired) after the
    request was authorized, the request is REJECTED and its hold released: revoking an agent
    stops payments that haven't left yet, not just new requests.
    Check `.state == "executing"` before paying.
    """
    pr = await session.get(PaymentRequest, payment_request_id)
    if pr is None:
        raise NotFound(f"payment request {payment_request_id} not found")
    await lock_agent(session, pr.agent_id)
    pr = await session.get(
        PaymentRequest, payment_request_id, with_for_update=True, populate_existing=True
    )
    if pr.state != RequestState.AUTHORIZED.value:
        raise NotExecutable(f"payment request {pr.id} is {pr.state}, not authorized")

    approval = await session.scalar(
        select(Approval).where(Approval.payment_request_id == pr.id).with_for_update()
    )
    agent = await session.get(Agent, pr.agent_id)
    if not is_active(agent, now):
        reason = Reason(
            "agent.inactive", Decision.BLOCK, "the agent was revoked or expired before execution"
        )
        if approval is not None:
            approval.status = ApprovalStatus.REJECTED.value
            approval.decided_by = "system"
            approval.decided_at = now
            approval.note = "agent revoked or expired before execution"
        pr.state = RequestState.REJECTED.value
        pr.decision_reasons = [*pr.decision_reasons, reason.to_json()]
        pr.updated_at = now
        await _release_hold(session, pr)
        await session.flush()
        return pr

    if approval is not None:
        if approval.status != ApprovalStatus.APPROVED.value:
            raise NotExecutable(f"approval is {approval.status}")
        if now >= approval.execute_before:
            await _expire(session, approval, pr, now, "approved but not executed in time")
            return pr
        approval.status = ApprovalStatus.CONSUMED.value

    pr.state = RequestState.EXECUTING.value
    pr.updated_at = now
    await session.flush()
    return pr


async def remaining_budget(session: AsyncSession, agent_id: int, now: datetime) -> dict | None:
    found = await active_policy(session, agent_id)
    if found is None:
        return None
    policy_id, policy = found
    summary: dict = {"policy_id": policy_id, "policy": policy.to_json()}
    if policy.budget is not None:
        start, end = period_bounds(now, policy.budget.period, policy.timezone)
        used = await usage_in_period(session, agent_id, start, end)
        summary["budget"] = {
            "period": policy.budget.period,
            "period_start": start.isoformat(),
            "period_end": end.isoformat(),
            "limit_paise": policy.budget.amount_paise,
            "used_paise": used,
            "remaining_paise": max(policy.budget.amount_paise - used, 0),
        }
    return summary
