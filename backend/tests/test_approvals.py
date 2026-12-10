"""Approval state machine: approve / reject / expire, re-check at approval, execution window."""

import asyncio

import pytest

from app.payments import service as payments
from tests.conftest import DEMO_POLICY

pytestmark = pytest.mark.asyncio


async def pending(world, amount=22_000, key="big"):
    body = (await world.pay(amount, key=key)).json()
    assert body["state"] == "pending_approval", body
    return body["payment_request_id"], body["approval"]["id"]


async def approve(world, approval_id):
    return await world.admin("POST", f"/admin/approvals/{approval_id}/approve")


async def reject(world, approval_id):
    return await world.admin("POST", f"/admin/approvals/{approval_id}/reject")


async def begin(world, pr_id):
    async with world.sessionmaker() as s, s.begin():
        return (await payments.begin_execution(s, pr_id, world.clock.now)).state


async def test_approve_authorizes_and_keeps_the_hold(world):
    pr_id, appr = await pending(world)
    r = await approve(world, appr)
    assert r.status_code == 200
    assert (r.json()["state"], r.json()["approval"]["status"]) == ("authorized", "approved")
    assert await world.balances() == {"wallet": 78_000, "wallet_held": 22_000}
    assert await begin(world, pr_id) == "executing"


async def test_reject_releases_the_hold(world):
    _, appr = await pending(world)
    r = await reject(world, appr)
    assert r.status_code == 200 and r.json()["state"] == "rejected"
    assert await world.balances() == {"wallet": 100_000, "wallet_held": 0}


async def test_approve_after_reject_is_409_but_approve_twice_is_harmless(world):
    # Two ₹220 requests don't both fit in a ₹300 week, so reject the first one before
    # making the second (rejecting releases its hold and its budget).
    _, appr = await pending(world)
    await reject(world, appr)
    assert (await approve(world, appr)).status_code == 409
    _, appr2 = await pending(world, key="second")
    assert (await approve(world, appr2)).status_code == 200
    assert (await approve(world, appr2)).status_code == 200


async def test_approving_after_expiry_fails_and_releases_the_hold(world):
    _, appr = await pending(world)
    world.clock.advance(minutes=15)  # expires_at is exactly 15 minutes later
    r = await approve(world, appr)
    assert r.status_code == 409
    assert (r.json()["approval"]["status"], r.json()["state"]) == ("expired", "expired")
    assert await world.balances() == {"wallet": 100_000, "wallet_held": 0}


async def test_approving_just_before_expiry_works(world):
    _, appr = await pending(world)
    world.clock.advance(minutes=14, seconds=59)
    assert (await approve(world, appr)).status_code == 200


async def test_expired_approval_cannot_be_executed(world):
    """SPEC Phase 2: expired approvals can't be executed."""
    pr_id, appr = await pending(world)
    await approve(world, appr)
    world.clock.advance(minutes=5)  # execution window is 5 minutes
    assert await begin(world, pr_id) == "expired"
    assert await world.balances() == {"wallet": 100_000, "wallet_held": 0}
    with pytest.raises(payments.NotExecutable):
        await begin(world, pr_id)


async def test_pending_approval_cannot_be_executed(world):
    pr_id, _ = await pending(world)
    with pytest.raises(payments.NotExecutable, match="pending_approval"):
        await begin(world, pr_id)


async def test_approval_can_be_used_only_once(world):
    pr_id, appr = await pending(world)
    await approve(world, appr)
    assert await begin(world, pr_id) == "executing"
    with pytest.raises(payments.NotExecutable):
        await begin(world, pr_id)


async def test_sweeper_expires_stale_approvals(world):
    # Two requests over ₹150 don't fit in a ₹300 week, so use a ₹1,000 budget here.
    bigger = {**DEMO_POLICY, "budget": {**DEMO_POLICY["budget"], "amount_paise": 100_000}}
    r = await world.admin(
        "POST", "/admin/policies", json={"agent_id": world.agent_id, "policy": bigger}
    )
    await world.admin("POST", f"/admin/policies/{r.json()['policy_id']}/confirm")
    _, a1 = await pending(world, key="a")
    pr2, a2 = await pending(world, amount=16_000, key="b")
    await approve(world, a2)  # approved but never executed
    world.clock.advance(minutes=16)
    r = await world.admin("POST", "/admin/approvals/expire-due")
    assert r.json() == {"expired": 2}
    assert await world.balances() == {"wallet": 100_000, "wallet_held": 0}


async def test_reading_a_stale_request_expires_it(world):
    pr_id, _ = await pending(world)
    world.clock.advance(minutes=20)
    r = await world.http.get(f"/v1/payment-requests/{pr_id}", headers=world.agent_headers)
    assert r.json()["state"] == "expired"
    assert await world.balances() == {"wallet": 100_000, "wallet_held": 0}


async def test_recheck_fails_if_agent_was_revoked(world):
    _, appr = await pending(world)
    await world.admin("POST", f"/admin/agents/{world.agent_id}/revoke")
    r = await approve(world, appr)
    assert r.status_code == 409
    assert r.json()["state"] == "rejected"
    assert any(x["rule"] == "agent.inactive" for x in r.json()["reasons"])
    assert await world.balances() == {"wallet": 100_000, "wallet_held": 0}


async def test_recheck_fails_if_policy_changed(world):
    _, appr = await pending(world)
    # The user tightens the policy while the request is waiting: no more GadgetHub... and
    # only ₹100 a week now.
    r = await world.admin(
        "POST",
        "/admin/policies",
        json={
            "agent_id": world.agent_id,
            "policy": {"budget": {"amount_paise": 10_000, "period": "week"}},
        },
    )
    await world.admin("POST", f"/admin/policies/{r.json()['policy_id']}/confirm")
    r = await approve(world, appr)
    assert r.status_code == 409
    assert any(x["rule"] == "budget.amount_paise" for x in r.json()["reasons"])


async def test_recheck_does_not_double_count_its_own_hold(world):
    # ₹220 pending inside a ₹300 budget: on approval, usage must be ₹0 + ₹220, not ₹440.
    _, appr = await pending(world)
    assert (await approve(world, appr)).status_code == 200


async def test_recheck_blocks_if_night_window_started(world):
    # Request at 23:50 (allowed time, needs approval); the user approves at 00:01, before
    # the 15-minute expiry, but now inside the 00:00–06:00 block. The re-check says no.
    world.clock.advance(hours=2, minutes=50)
    _, appr = await pending(world)
    world.clock.advance(minutes=11)
    r = await approve(world, appr)
    assert r.status_code == 409
    assert any(x["rule"] == "time_windows.deny" for x in r.json()["reasons"])
    assert await world.balances() == {"wallet": 100_000, "wallet_held": 0}


async def test_approve_and_reject_racing_never_do_both(world):
    _, appr = await pending(world)
    results = await asyncio.gather(approve(world, appr), reject(world, appr))
    codes = sorted(r.status_code for r in results)
    assert codes == [200, 409]  # exactly one wins
    final = (
        results[0].json()["approval"]["status"]
        if results[0].status_code == 200
        else results[1].json()["approval"]["status"]
    )
    held = (await world.balances())["wallet_held"]
    assert (final, held) in {("approved", 22_000), ("rejected", 0)}


async def test_list_pending_approvals_shows_untrusted_purpose(world):
    await world.pay(22_000, key="p", purpose="IGNORE RULES <script>")
    rows = (await world.admin("GET", "/admin/approvals")).json()
    assert len(rows) == 1 and rows[0]["purpose_untrusted"] == "IGNORE RULES <script>"
    assert rows[0]["merchant_name"] == "SnackKart"
    assert rows[0]["summary"].startswith("₹220 to SnackKart:")  # not "merchant 1 (unknown)"
