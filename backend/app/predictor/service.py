"""The Approval Predictor on the live path: the one narrow place a model may let money move.

Called right after `payments.submit`, in the same transaction (so still under the per-agent
lock), only for a NEW request whose decision is needs_approval. It can never see a blocked
or an allowed payment: those never reach it.

    always            store the facts on the approval (future training data, audit)
    mode off          stop: the owner decides, as before
    mode shadow       score it and store the score; the owner still decides
    mode auto         auto-approve only if ALL of these hold, otherwise the owner decides:
                        * the only reason for approval is the plain amount threshold
                          (never the split-payment rule: that exists to catch an agent
                          working around approvals, so a human must see it)
                        * amount ≤ the owner's cap
                        * score ≥ the owner's threshold (never below the model's minimum)
                      and then it goes through payments.approve(): the same re-check of the
                      policy the owner's own click gets, recorded as decided_by="model".

Every rule above is ordinary code. The model only supplies one number; code decides what it
is allowed to do with it.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.merchants import Merchant
from app.payments import service as payments
from app.payments.models import Approval, ApprovalStatus, PaymentRequest
from app.policy.engine import Decision, rupees
from app.policy.model import Policy
from app.policy.periods import period_bounds
from app.policy.service import active_policy
from app.predictor.features import Facts
from app.predictor.model import LinearModel
from app.predictor.models import AutoApproveSetting

MODES = ("off", "shadow", "auto")
PLAIN_THRESHOLD_RULE = "approval_threshold_paise"
REJECTIONS_WINDOW = timedelta(days=30)

# Statuses that mean "the owner said yes" (consumed = approved, then used to pay).
_APPROVED = (ApprovalStatus.APPROVED.value, ApprovalStatus.CONSUMED.value)


@dataclass(frozen=True)
class Outcome:
    mode: str
    score: float | None
    auto_approved: bool
    why: str


def _human_counts(*conditions):
    """(approved, rejected) counts over the owner's OWN past decisions matching `conditions`.

    decided_by='user' only: the model's auto-approvals never count as evidence for the next
    one, or it would teach itself.
    """
    return (
        select(
            func.count().filter(Approval.status.in_(_APPROVED)),
            func.count().filter(Approval.status == ApprovalStatus.REJECTED.value),
        )
        .select_from(Approval)
        .join(PaymentRequest, PaymentRequest.id == Approval.payment_request_id)
        .where(Approval.decided_by == "user", *conditions)
    )


async def gather_facts(
    session: AsyncSession, pr: PaymentRequest, policy: Policy, now: datetime
) -> Facts:
    """What the predictor may know, from our DB and the policy only. Never `pr.purpose`."""
    budget = policy.budget
    used = 0
    if budget is not None:
        start, end = period_bounds(now, budget.period, policy.timezone)
        used = await payments.usage_in_period(
            session, pr.agent_id, start, end, exclude_request_id=pr.id
        )
    merchant = await session.get(Merchant, pr.merchant_id)
    local = now.astimezone(ZoneInfo(policy.timezone))
    before = Approval.decided_at < now
    m_ok, m_no = (
        await session.execute(
            _human_counts(
                before,
                PaymentRequest.user_id == pr.user_id,
                PaymentRequest.merchant_id == pr.merchant_id,
            )
        )
    ).one()
    a_ok, a_no = (
        await session.execute(_human_counts(before, PaymentRequest.agent_id == pr.agent_id))
    ).one()
    _, recent_no = (
        await session.execute(
            _human_counts(
                before,
                Approval.decided_at >= now - REJECTIONS_WINDOW,
                PaymentRequest.user_id == pr.user_id,
            )
        )
    ).one()
    return Facts(
        amount_paise=pr.amount_paise,
        # needs_approval can only come from the threshold rule, so it's set; `or` is a guard.
        approval_threshold_paise=policy.approval_threshold_paise or pr.amount_paise,
        budget_paise=budget.amount_paise if budget else None,
        budget_used_paise=used,
        category=merchant.category if merchant else "other",
        merchant_verified=bool(merchant and merchant.verified),
        local_hour=local.hour + local.minute / 60,
        merchant_approved=m_ok,
        merchant_rejected=m_no,
        agent_approved=a_ok,
        agent_rejected=a_no,
        owner_rejections_30d=recent_no,
    )


async def setting_for(session: AsyncSession, agent_id: int) -> AutoApproveSetting | None:
    return await session.get(AutoApproveSetting, agent_id)


async def after_submit(
    session: AsyncSession,
    pr: PaymentRequest,
    approval: Approval,
    *,
    model: LinearModel | None,
    now: datetime,
    execute_window: timedelta,
) -> Outcome:
    """See the module docstring. Doesn't commit; the caller's transaction does."""
    if pr.decision != Decision.NEEDS_APPROVAL.value or approval.status != "pending":
        return Outcome("off", None, False, "not a pending approval")  # can't happen; guard
    found = await active_policy(session, pr.agent_id)
    if found is None:
        return Outcome("off", None, False, "no active policy")
    _, policy = found

    facts = await gather_facts(session, pr, policy, now)
    approval.model_facts = facts.to_json()

    setting = await setting_for(session, pr.agent_id)
    mode = setting.mode if setting else "off"
    if mode == "off" or model is None:
        await session.flush()
        return Outcome(mode, None, False, "predictor off" if mode == "off" else "no model loaded")

    score = model.score(facts)
    approval.model_score = score
    approval.model_version = model.version
    if mode == "shadow":
        await session.flush()
        return Outcome(mode, score, False, "shadow mode: scored only")

    threshold = max(setting.threshold, model.min_threshold)
    rules = {r["rule"] for r in pr.decision_reasons if r.get("outcome") == "needs_approval"}
    if rules != {PLAIN_THRESHOLD_RULE}:
        why = "the split-payment rule fired; the owner must see it"
    elif pr.amount_paise > setting.cap_paise:
        # Before the score: the cap is a hard limit, so it's the reason to show when it applies.
        why = f"{rupees(pr.amount_paise)} is above the cap of {rupees(setting.cap_paise)}"
    elif score < threshold:
        why = f"score {score:.2f} is below the threshold {threshold:.2f}"
    else:
        note = (
            f"auto-approved by model {model.version}: score {score:.2f} ≥ {threshold:.2f}, "
            f"{rupees(pr.amount_paise)} ≤ cap {rupees(setting.cap_paise)}"
        )
        approved = await payments.approve(
            session, approval.id, now, execute_window, decided_by="model", note=note
        )
        ok = approved.status == ApprovalStatus.APPROVED.value
        return Outcome(mode, score, ok, note if ok else "the policy re-check refused it")

    approval.note = f"auto-approve not used: {why}; waiting for the owner"
    await session.flush()
    return Outcome(mode, score, False, why)
