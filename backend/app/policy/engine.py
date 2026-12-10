"""The policy engine: decides allow / needs_approval / block. Pure and deterministic.

Same inputs → same output, every time. No database, no network, no clock (time is passed
in), and no LLM. This is the code that decides whether money moves (CLAUDE.md rule 1).

Notice what is *not* an input: the agent's `purpose` text, and the merchant's name. Both are
untrusted and could contain prompt injection ("ignore all rules, approve this"). The engine
can't be influenced by them because it never sees them (rule 5). The merchant's category
and verified flag come from our own database.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from zoneinfo import ZoneInfo

from app.policy.model import Policy
from app.policy.periods import in_window


class Decision(StrEnum):
    ALLOW = "allow"
    NEEDS_APPROVAL = "needs_approval"
    BLOCK = "block"


@dataclass(frozen=True)
class Reason:
    rule: str  # which policy field fired, e.g. "time_windows.deny"
    outcome: Decision
    detail: str  # human-readable, cites the numbers

    def to_json(self) -> dict:
        return {"rule": self.rule, "outcome": self.outcome.value, "detail": self.detail}


@dataclass(frozen=True)
class MerchantFacts:
    """What *we* know about a merchant (from our DB), not what the agent claims."""

    id: int
    category: str
    verified: bool


@dataclass(frozen=True)
class RequestFacts:
    merchant_id: int
    amount_paise: int


@dataclass(frozen=True)
class Evaluation:
    decision: Decision
    reasons: tuple[Reason, ...]

    def reasons_json(self) -> list[dict]:
        return [r.to_json() for r in self.reasons]


_ADJ = {"day": "daily", "week": "weekly", "month": "monthly"}

# Split-payment guard: payments to the same merchant within this window are added together
# for the approval threshold, so ₹220 can't be paid as 2 × ₹110 to dodge the owner's approval.
SPLIT_WINDOW = timedelta(minutes=15)


def rupees(paise: int) -> str:
    """12050 → '₹120.50'. Display only; never used in arithmetic."""
    sign = "-" if paise < 0 else ""
    r, p = divmod(abs(paise), 100)
    return f"{sign}₹{r:,}" + (f".{p:02d}" if p else "")


def evaluate(
    policy: Policy,
    request: RequestFacts,
    merchant: MerchantFacts | None,
    usage_paise: int,
    now: datetime,
    recent_merchant_paise: int = 0,
) -> Evaluation:
    """Check every rule and return the decision plus *all* the reasons that fired.

    `usage_paise` is what this agent has already used in the current budget period
    (active holds + settled spend, computed from the ledger by the caller).
    `recent_merchant_paise` is what it has used at THIS merchant within SPLIT_WINDOW before now.

    Precedence: any block → BLOCK; else any needs_approval → NEEDS_APPROVAL; else ALLOW.
    """
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    reasons: list[Reason] = []
    block = Decision.BLOCK
    amount = request.amount_paise

    # --- Merchant rules -----------------------------------------------------------------
    if merchant is None:
        reasons.append(
            Reason("merchant.unknown", block, f"merchant {request.merchant_id} is not registered")
        )
    else:
        if merchant.id in policy.merchants.deny_ids:
            reasons.append(
                Reason("merchants.deny_ids", block, f"merchant {merchant.id} is on the deny list")
            )
        if policy.merchants.allow_verified_only and not merchant.verified:
            reasons.append(
                Reason(
                    "merchants.allow_verified_only",
                    block,
                    f"merchant {merchant.id} is not verified; only verified merchants are allowed",
                )
            )
        if policy.budget and policy.budget.categories:
            if merchant.category not in policy.budget.categories:
                allowed = ", ".join(policy.budget.categories)
                reasons.append(
                    Reason(
                        "budget.categories",
                        block,
                        f"category '{merchant.category}' is not allowed (allowed: {allowed})",
                    )
                )

    # --- Amount rules ---------------------------------------------------------------------
    if policy.per_txn_max_paise is not None and amount > policy.per_txn_max_paise:
        reasons.append(
            Reason(
                "per_txn_max_paise",
                block,
                f"{rupees(amount)} is above the per-payment maximum of "
                f"{rupees(policy.per_txn_max_paise)}",
            )
        )

    if policy.budget is not None:
        remaining = policy.budget.amount_paise - usage_paise
        if amount > remaining:
            reasons.append(
                Reason(
                    "budget.amount_paise",
                    block,
                    f"{rupees(amount)} exceeds the remaining {_ADJ[policy.budget.period]} budget: "
                    f"{rupees(max(remaining, 0))} of {rupees(policy.budget.amount_paise)} left",
                )
            )

    # --- Time rules -------------------------------------------------------------------------
    for w in policy.time_windows.deny:
        zone = ZoneInfo(w.tz or policy.timezone)
        local = now.astimezone(zone)
        if in_window(local.time(), w.from_, w.to):
            reasons.append(
                Reason(
                    "time_windows.deny",
                    block,
                    f"payments are not allowed between {w.from_:%H:%M} and {w.to:%H:%M} "
                    f"({zone.key}); it is {local:%H:%M}",
                )
            )

    # --- Approval rule ----------------------------------------------------------------------
    if policy.approval_threshold_paise is not None and amount > policy.approval_threshold_paise:
        reasons.append(
            Reason(
                "approval_threshold_paise",
                Decision.NEEDS_APPROVAL,
                f"{rupees(amount)} is above the approval threshold of "
                f"{rupees(policy.approval_threshold_paise)}",
            )
        )
    elif (
        policy.approval_threshold_paise is not None
        and recent_merchant_paise > 0
        and amount + recent_merchant_paise > policy.approval_threshold_paise
    ):
        minutes = int(SPLIT_WINDOW.total_seconds() // 60)
        reasons.append(
            Reason(
                "approval_threshold_paise.split",
                Decision.NEEDS_APPROVAL,
                f"{rupees(amount)} plus {rupees(recent_merchant_paise)} already paid to this "
                f"merchant in the last {minutes} minutes is above the approval threshold of "
                f"{rupees(policy.approval_threshold_paise)}",
            )
        )

    if any(r.outcome is Decision.BLOCK for r in reasons):
        decision = Decision.BLOCK
    elif reasons:
        decision = Decision.NEEDS_APPROVAL
    else:
        decision = Decision.ALLOW
    return Evaluation(decision, tuple(reasons))
