"""The budget can't be overspent by concurrent requests.

20 requests of ₹100 fire at the same moment against a ₹300 weekly budget. Without the
per-agent lock, several would read "₹300 left" before any hold was written, and all of
them would pass. With it, exactly 3 succeed.
"""

import asyncio

import pytest

from app.ledger.verify import verify_chain

pytestmark = pytest.mark.asyncio


async def test_20_parallel_requests_cannot_overspend_a_300_budget(world):
    responses = await asyncio.gather(*(world.pay(10_000, key=f"race-{i}") for i in range(20)))
    decisions = [r.json()["decision"] for r in responses]

    assert all(r.status_code == 201 for r in responses)
    # Exactly 3 get through: the first is allowed, the next 2 need approval because of the
    # split rule (same merchant within 15 minutes, together above ₹150); both still hold money.
    assert decisions.count("allow") + decisions.count("needs_approval") == 3
    assert decisions.count("block") == 17
    assert await world.balances() == {"wallet": 70_000, "wallet_held": 30_000}
    limits = (await world.http.get("/v1/limits", headers=world.agent_headers)).json()
    assert limits["budget"]["remaining_paise"] == 0
    async with world.sessionmaker() as s:
        assert (await verify_chain(s)).ok


async def test_parallel_duplicates_of_one_request_hold_once(world):
    responses = await asyncio.gather(*(world.pay(12_000, key="same") for _ in range(30)))
    ids = {r.json()["payment_request_id"] for r in responses}
    assert len(ids) == 1
    assert sorted(r.status_code for r in responses).count(201) == 1
    assert await world.balances() == {"wallet": 88_000, "wallet_held": 12_000}
