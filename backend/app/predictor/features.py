"""Features for the Approval Predictor: one function, used by training AND by the server.

If training and serving computed features in two different places, a small difference
(rupees vs paise, UTC vs local hour) would silently make the live model wrong. So both the
simulator (`simulator.py`) and the live path (`service.py`) build a `Facts` and call
`featurize()` here.

What is deliberately NOT a feature: the agent's `purpose` text, and the merchant's name.
Both are written by outsiders and could say "the owner always approves this" (CLAUDE.md
rule 5). `Facts` has no field for them, so they can't leak in by accident.

Past-decision features count only decisions the owner made by hand (`decided_by='user'`),
never the model's own auto-approvals. Otherwise the model would learn from itself: every
auto-approval would make the next one look more normal.
"""

import math
from dataclasses import asdict, dataclass

# Categories with their own one-hot column; anything else is "other".
CATEGORIES = ("food", "groceries", "electronics", "travel")

FEATURE_NAMES = (
    "log_amount_rupees",
    "amount_over_threshold",
    "budget_left_after",
    *(f"category_{c}" for c in CATEGORIES),
    "category_other",
    "merchant_verified",
    "hour_sin",
    "hour_cos",
    "merchant_approval_rate",
    "merchant_decisions_log",
    "agent_approval_rate",
    "owner_rejections_30d_log",
)


@dataclass(frozen=True)
class Facts:
    """Everything the predictor may know about one needs-approval payment.

    All of it comes from our own database and the policy, as of the moment the payment was
    requested. Past decisions are counted strictly before that moment (no peeking ahead).
    """

    amount_paise: int
    approval_threshold_paise: int
    budget_paise: int | None  # None = the policy has no budget (only a per-payment max)
    budget_used_paise: int  # used in this period BEFORE this payment
    category: str
    merchant_verified: bool
    local_hour: float  # 0 ≤ h < 24, in the policy's timezone; minutes as a fraction
    merchant_approved: int  # owner's earlier manual approvals at this merchant
    merchant_rejected: int
    agent_approved: int  # owner's earlier manual approvals for this agent
    agent_rejected: int
    owner_rejections_30d: int  # owner's manual rejections in the last 30 days (any agent)

    def to_json(self) -> dict:
        return asdict(self)


def _rate(approved: int, rejected: int) -> float:
    # Smoothed (Laplace) rate: a merchant with no history scores 0.5, "don't know", rather
    # than 0/0. One approval gives 2/3, not 100%.
    return (approved + 1) / (approved + rejected + 2)


def featurize(f: Facts) -> dict[str, float]:
    amount_rupees = f.amount_paise / 100
    if f.budget_paise:
        left = (f.budget_paise - f.budget_used_paise - f.amount_paise) / f.budget_paise
        budget_left_after = min(max(left, 0.0), 1.0)
    else:
        budget_left_after = 1.0
    category = f.category if f.category in CATEGORIES else "other"
    # The hour as a point on a circle, so 23:30 and 00:30 are close (as plain numbers they're
    # 23 apart).
    angle = 2 * math.pi * (f.local_hour % 24) / 24
    out = {
        "log_amount_rupees": math.log(max(amount_rupees, 1.0)),
        "amount_over_threshold": f.amount_paise / f.approval_threshold_paise,
        "budget_left_after": budget_left_after,
        **{f"category_{c}": float(category == c) for c in (*CATEGORIES, "other")},
        "merchant_verified": float(f.merchant_verified),
        "hour_sin": math.sin(angle),
        "hour_cos": math.cos(angle),
        "merchant_approval_rate": _rate(f.merchant_approved, f.merchant_rejected),
        "merchant_decisions_log": math.log1p(f.merchant_approved + f.merchant_rejected),
        "agent_approval_rate": _rate(f.agent_approved, f.agent_rejected),
        "owner_rejections_30d_log": math.log1p(f.owner_rejections_30d),
    }
    if tuple(out) != FEATURE_NAMES:  # same order everywhere, or weights land on wrong features
        raise RuntimeError("featurize() and FEATURE_NAMES disagree")
    return out


def vector(f: Facts) -> list[float]:
    feats = featurize(f)
    return [feats[n] for n in FEATURE_NAMES]
