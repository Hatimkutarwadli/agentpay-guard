"""Table-driven policy engine tests (SPEC Phase 2: 30+ cases).

Each row: a scenario name, the request, the merchant (or None if unknown), how much budget
is already used, the time (India), and the expected decision plus the rules that must fire.
The engine is pure, so these run without a database.
"""

from dataclasses import dataclass, field
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from app.policy.engine import Decision, MerchantFacts, RequestFacts, evaluate, rupees
from app.policy.model import Policy

IST = ZoneInfo("Asia/Kolkata")
A, N, B = Decision.ALLOW, Decision.NEEDS_APPROVAL, Decision.BLOCK

DEMO = Policy.parse(
    {
        "budget": {"amount_paise": 30_000, "period": "week", "categories": ["food"]},
        "approval_threshold_paise": 15_000,
        "per_txn_max_paise": 50_000,
        "time_windows": {"deny": [{"from": "00:00", "to": "06:00"}]},
        "merchants": {"allow_verified_only": True, "deny_ids": [13]},
    }
)
NIGHT_OWL = Policy.parse(  # a window that crosses midnight
    {"time_windows": {"deny": [{"from": "22:00", "to": "02:00"}]}}
)
OPEN = Policy.parse({})  # no rules at all
NO_BUDGET_CATEGORIES = Policy.parse(
    {"budget": {"amount_paise": 100_000, "period": "day"}, "approval_threshold_paise": 50_000}
)
UTC_WINDOW = Policy.parse(  # window in a different timezone than the policy default
    {"time_windows": {"deny": [{"from": "09:00", "to": "17:00", "tz": "UTC"}]}}
)

SNACKKART = MerchantFacts(1, "food", True)
UNVERIFIED_FOOD = MerchantFacts(2, "food", False)
GADGETS = MerchantFacts(3, "electronics", True)
DENIED = MerchantFacts(13, "food", True)


def at(day: int, hh: int, mm: int = 0) -> datetime:
    """December 2026 in India. 7 Dec is a Monday, 13 Dec is a Sunday."""
    return datetime(2026, 12, day, hh, mm, tzinfo=IST)


WED_9PM = at(9, 21)


@dataclass
class Case:
    name: str
    amount: int
    expected: Decision
    rules: set[str] = field(default_factory=set)  # rules that must appear in the reasons
    policy: Policy = DEMO
    merchant: MerchantFacts | None = SNACKKART
    used: int = 0
    now: datetime = WED_9PM


CASES = [
    # --- The SPEC §3 demo ----------------------------------------------------------------------
    Case("demo: ₹120 at 9pm → allowed", 12_000, A),
    Case("demo: ₹220 → needs approval", 22_000, N, {"approval_threshold_paise"}),
    Case("demo: ₹120 at 1am → blocked", 12_000, B, {"time_windows.deny"}, now=at(10, 1)),
    # --- Approval threshold boundary ("above ₹150") ---------------------------------------------
    Case("exactly ₹150 is not above the threshold", 15_000, A),
    Case("₹150.01 is above the threshold", 15_001, N, {"approval_threshold_paise"}),
    Case("1 paisa is allowed", 1, A),
    # --- Per-transaction maximum -----------------------------------------------------------------
    Case(
        "exactly the per-txn max is not over it (but is over the ₹300 budget)",
        50_000,
        B,
        {"budget.amount_paise"},
    ),
    Case("above per-txn max → blocked", 50_001, B, {"per_txn_max_paise"}),
    Case(
        "per-txn max wins over approval",
        60_000,
        B,
        {"per_txn_max_paise", "approval_threshold_paise"},
        used=0,
    ),
    # --- Budget --------------------------------------------------------------------------------
    Case("fits exactly in remaining budget", 10_000, A, used=20_000),
    Case("1 paisa over remaining budget", 10_001, B, {"budget.amount_paise"}, used=20_000),
    Case("budget fully used → blocked", 100, B, {"budget.amount_paise"}, used=30_000),
    Case("over budget beats needs-approval", 22_000, B, {"budget.amount_paise"}, used=10_000),
    Case("budget used beyond limit (shouldn't happen) → blocked", 1, B, used=35_000),
    # --- Merchants ------------------------------------------------------------------------------
    Case("unknown merchant → blocked", 1_000, B, {"merchant.unknown"}, merchant=None),
    Case(
        "unverified merchant → blocked",
        1_000,
        B,
        {"merchants.allow_verified_only"},
        merchant=UNVERIFIED_FOOD,
    ),
    Case("merchant on deny list → blocked", 1_000, B, {"merchants.deny_ids"}, merchant=DENIED),
    Case("wrong category → blocked", 1_000, B, {"budget.categories"}, merchant=GADGETS),
    Case(
        "unverified merchant allowed when policy doesn't require verified",
        1_000,
        A,
        policy=OPEN,
        merchant=UNVERIFIED_FOOD,
    ),
    Case(
        "no category list = any category", 1_000, A, policy=NO_BUDGET_CATEGORIES, merchant=GADGETS
    ),
    Case(
        "unknown merchant blocked even with an empty policy",
        1_000,
        B,
        {"merchant.unknown"},
        policy=OPEN,
        merchant=None,
    ),
    # --- Time windows -----------------------------------------------------------------------------
    Case("00:00 exactly is inside 00:00–06:00", 1_000, B, {"time_windows.deny"}, now=at(10, 0, 0)),
    Case("05:59 is inside", 1_000, B, {"time_windows.deny"}, now=at(10, 5, 59)),
    Case("06:00 exactly is outside (end is exclusive)", 1_000, A, now=at(10, 6, 0)),
    Case("23:59 is outside 00:00–06:00", 1_000, A, now=at(9, 23, 59)),
    Case(
        "crossing midnight: 23:30 inside 22:00–02:00",
        1_000,
        B,
        {"time_windows.deny"},
        policy=NIGHT_OWL,
        now=at(9, 23, 30),
    ),
    Case("crossing midnight: 01:59 inside", 1_000, B, policy=NIGHT_OWL, now=at(10, 1, 59)),
    Case("crossing midnight: 02:00 outside", 1_000, A, policy=NIGHT_OWL, now=at(10, 2, 0)),
    Case("crossing midnight: noon outside", 1_000, A, policy=NIGHT_OWL, now=at(10, 12, 0)),
    Case("crossing midnight: 22:00 exactly inside", 1_000, B, policy=NIGHT_OWL, now=at(9, 22, 0)),
    Case(
        "window in UTC: 15:00 IST = 09:30 UTC → inside 09–17 UTC",
        1_000,
        B,
        {"time_windows.deny"},
        policy=UTC_WINDOW,
        now=at(9, 15, 0),
    ),
    Case(
        "window in UTC: 14:00 IST = 08:30 UTC → outside",
        1_000,
        A,
        policy=UTC_WINDOW,
        now=at(9, 14, 0),
    ),
    Case(
        "UTC input time is converted to India time first",
        1_000,
        B,
        {"time_windows.deny"},
        now=datetime(2026, 12, 9, 20, 0, tzinfo=ZoneInfo("UTC")),
    ),  # = 01:30 IST
    # --- Several rules at once: all reasons reported ---------------------------------------------
    Case(
        "night + unknown merchant + over max: every reason listed",
        60_000,
        B,
        {"time_windows.deny", "merchant.unknown", "per_txn_max_paise"},
        merchant=None,
        now=at(10, 3),
    ),
    Case(
        "needs approval AND wrong category → block, both listed",
        20_000,
        B,
        {"budget.categories", "approval_threshold_paise"},
        merchant=GADGETS,
    ),
    Case("empty policy allows a big payment at a known merchant", 10_000_000, A, policy=OPEN),
]


@pytest.mark.parametrize("case", CASES, ids=[c.name for c in CASES])
def test_policy_case(case: Case):
    result = evaluate(
        case.policy,
        RequestFacts(case.merchant.id if case.merchant else 404, case.amount),
        case.merchant,
        case.used,
        case.now,
    )
    fired = {r.rule for r in result.reasons}
    assert result.decision is case.expected, result.reasons
    assert case.rules <= fired, f"expected {case.rules} in {fired}"
    if case.expected is A:
        assert result.reasons == ()


def test_there_are_at_least_30_cases():
    assert len(CASES) >= 30


def test_engine_is_deterministic():
    args = (DEMO, RequestFacts(1, 22_000), SNACKKART, 5_000, WED_9PM)
    assert all(evaluate(*args) == evaluate(*args) for _ in range(100))


def test_reasons_cite_the_numbers():
    result = evaluate(DEMO, RequestFacts(1, 22_000), SNACKKART, 10_000, WED_9PM)
    details = " ".join(r.detail for r in result.reasons)
    assert "₹220" in details and "₹200" in details  # amount and what's left


def test_naive_time_is_rejected():
    with pytest.raises(ValueError):
        evaluate(DEMO, RequestFacts(1, 100), SNACKKART, 0, datetime(2026, 12, 9, 21))


@pytest.mark.parametrize(
    "paise, text", [(12_000, "₹120"), (12_050, "₹120.50"), (5, "₹0.05"), (10_000_000, "₹100,000")]
)
def test_rupees_formatting(paise, text):
    assert rupees(paise) == text
