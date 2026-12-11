"""Phase 4 decision B: splitting a purchase to dodge the approval threshold doesn't work.

₹220 needs the owner's approval (threshold ₹150). An agent that pays 2 × ₹110 to the same
merchant within 15 minutes gets the second one sent for approval too.
"""

from datetime import UTC, datetime, timedelta

import pytest

from app.policy.engine import (
    SPLIT_WINDOW,
    Decision,
    MerchantFacts,
    RequestFacts,
    evaluate,
)
from app.policy.model import Policy
from tests.conftest import DEMO_POLICY

NOON_UTC = datetime(2026, 12, 9, 6, 30, tzinfo=UTC)  # 12:00 IST, outside the night window
SNACK = MerchantFacts(1, "food", True)


def decide(amount, recent):
    return evaluate(Policy.parse(DEMO_POLICY), RequestFacts(1, amount), SNACK, 0, NOON_UTC, recent)


@pytest.mark.parametrize(
    "amount, recent, expected",
    [
        (11_000, 0, Decision.ALLOW),  # first half of a split: fine on its own
        (11_000, 11_000, Decision.NEEDS_APPROVAL),  # second half: ₹220 together
        (4_001, 11_000, Decision.NEEDS_APPROVAL),  # ₹150.01 together: above
        (4_000, 11_000, Decision.ALLOW),  # exactly ₹150 together: not above
        (22_000, 0, Decision.NEEDS_APPROVAL),  # plain threshold rule, unchanged
    ],
)
def test_split_rule_in_the_engine(amount, recent, expected):
    ev = decide(amount, recent)
    assert ev.decision is expected
    if expected is Decision.NEEDS_APPROVAL and amount <= 15_000:
        assert ev.reasons[0].rule == "approval_threshold_paise.split"
        assert "already paid to this merchant in the last 15 minutes" in ev.reasons[0].detail


def test_window_is_15_minutes():
    assert timedelta(minutes=15) == SPLIT_WINDOW


async def test_two_halves_of_a_split_payment(world):
    first = (await world.pay(11_000, key="half-1")).json()
    second = (await world.pay(11_000, key="half-2")).json()
    assert first["decision"] == "allow"
    assert second["decision"] == "needs_approval"
    assert second["reasons"][0]["rule"] == "approval_threshold_paise.split"


async def test_other_merchants_and_later_payments_are_not_affected(world):
    # Amounts stay well inside the ₹300 weekly budget, so only the split rule is in play.
    await world.pay(10_000, key="snack")
    other = (await world.pay(10_000, merchant="Chai Corner", key="chai")).json()
    assert other["decision"] == "allow"  # different merchant
    world.clock.advance(minutes=15)
    edge = (await world.pay(6_000, key="snack-at-15")).json()
    assert edge["decision"] == "needs_approval"  # exactly 15 minutes later: still inside
    await world.admin("POST", f"/admin/approvals/{edge['approval']['id']}/reject")
    world.clock.advance(seconds=1)
    later = (await world.pay(6_000, key="snack-later")).json()
    assert later["decision"] == "allow"  # 15:01 later: the first one no longer counts


async def test_failed_or_rejected_payments_do_not_count(world):
    # A released hold gives the "recent" amount back, just like the budget.
    body = (await world.pay(22_000, key="big")).json()
    await world.admin("POST", f"/admin/approvals/{body['approval']['id']}/reject")
    assert (await world.pay(11_000, key="after-reject")).json()["decision"] == "allow"


async def test_approving_the_second_half_does_not_count_itself_twice(world):
    await world.pay(11_000, key="half-1")
    second = (await world.pay(11_000, key="half-2")).json()
    r = await world.admin("POST", f"/admin/approvals/{second['approval']['id']}/approve")
    assert r.status_code == 200 and r.json()["state"] == "authorized"


# --- Review fixes (Phase 4 review) -----------------------------------------------------------


async def test_requests_stamped_in_the_future_do_not_count_as_recent(world):
    """The split window ends at `now`: if a dev clock is moved back, payments it made "in
    the future" must not make every later payment need approval."""
    world.clock.advance(hours=1)
    assert (await world.pay(11_000, key="future")).json()["decision"] == "allow"
    world.clock.advance(hours=-1)
    assert (await world.pay(11_000, key="present")).json()["decision"] == "allow"


async def test_approval_after_midnight_counts_the_new_days_spend_in_full(world):
    """Re-check leaves the request's OWN hold out by id. The old code subtracted its amount
    from the new day's usage instead, which under-counted that day and let this through."""
    policy = {
        "budget": {"amount_paise": 30_000, "period": "day"},
        "approval_threshold_paise": 15_000,
        "timezone": "Asia/Kolkata",
    }
    r = await world.admin(
        "POST", "/admin/policies", json={"agent_id": world.agent_id, "policy": policy}
    )
    await world.admin("POST", f"/admin/policies/{r.json()['policy_id']}/confirm")
    world.clock.now = datetime(2026, 12, 9, 18, 20, tzinfo=UTC)  # 23:50 IST
    big = (await world.pay(20_000, key="late-night")).json()
    assert big["decision"] == "needs_approval"
    world.clock.advance(minutes=12)  # 00:02 IST: a new day
    for key in ("chai-1", "chai-2"):  # ₹280 of the new day's ₹300 is now held
        await world.pay(14_000, merchant="Chai Corner", key=key)
    world.clock.advance(minutes=1)
    r = await world.admin("POST", f"/admin/approvals/{big['approval']['id']}/approve")
    assert r.json()["state"] == "rejected"  # ₹280 + ₹200 > ₹300 today
