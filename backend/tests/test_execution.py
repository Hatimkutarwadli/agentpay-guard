"""Phase 3: executing payments on the simulated rail, webhooks, reconciliation.

SPEC "done when": duplicate and out-of-order webhooks don't double-settle, and a failed payment
releases its hold (wallet back where it was, no spend recorded).
"""

import asyncio
import itertools
import json

import pytest
from sqlalchemy import func, select

from app.ledger.models import JournalEntry
from app.ledger.verify import verify_chain
from app.payments.models import WebhookEvent
from app.rails.simulated import SIGNATURE_HEADER, sign
from tests.conftest import SIM_SECRET

pytestmark = pytest.mark.asyncio

START = {"wallet": 100_000, "wallet_held": 0}


async def authorized(world, amount=12_000, key="p1") -> int:
    body = (await world.pay(amount, key=key)).json()
    assert body["state"] == "authorized", body
    return body["payment_request_id"]


async def executed(world, amount=12_000, key="p1") -> tuple[int, list]:
    """An authorized payment sent to the rail. Returns (id, [processing event, final event])."""
    pr_id = await authorized(world, amount, key)
    assert await world.execute() == 1
    events = world.rail.events_for(f"pr_{pr_id}")
    assert [e.event_type.split(".")[1] for e in events] == [
        "processing",
        "failed" if amount % 100 == 13 else "succeeded",
    ]
    return pr_id, events


async def ledger_count(world, pr_id: int, kind: str) -> int:
    async with world.sessionmaker() as s:
        return await s.scalar(
            select(func.count())
            .select_from(JournalEntry)
            .where(JournalEntry.payment_request_id == pr_id, JournalEntry.kind == kind)
        )


def rail_ref(world, pr_id: int) -> str | None:
    """The simulated rail's own id for this payment (random), if it has one."""
    for p in world.rail.payments.values():
        if p.reference == f"pr_{pr_id}":
            return p.provider_ref
    return None


def custom_event(world, pr_id: int, status: str, amount: int | None, event_id: str):
    """A correctly signed event with whatever content we like (as if the rail sent it)."""
    ts = int(world.clock.now.timestamp())
    body = json.dumps(
        {
            "id": event_id,
            "type": f"payment.{status}",
            "created": ts,
            "data": {
                "payment_id": rail_ref(world, pr_id),
                "reference": f"pr_{pr_id}",
                "amount_paise": amount,
                "status": status,
                "failure_reason": "bank said no" if status == "failed" else None,
            },
        }
    ).encode()
    return body, {SIGNATURE_HEADER: sign(SIM_SECRET, body, ts)}


# --- Happy path and failure ------------------------------------------------------------------


async def test_allowed_payment_executes_and_settles(world):
    pr_id, (processing, final) = await executed(world)
    assert (await world.get(pr_id))["state"] == "executing"
    assert await world.balances() == {"wallet": 88_000, "wallet_held": 12_000}

    # Already "submitted" from the rail's own reply, so "processing" adds nothing.
    assert (await world.deliver(processing)).json()["outcome"] == "no_change"
    r = await world.deliver(final)
    assert r.status_code == 200 and r.json()["outcome"] == "applied"

    body = await world.get(pr_id)
    assert body["state"] == "settled"
    assert body["execution"]["status"] == "succeeded"
    assert body["execution"]["provider_ref"] == rail_ref(world, pr_id)
    assert await world.balances() == {"wallet": 88_000, "wallet_held": 0}
    assert await world.spent() == 12_000
    async with world.sessionmaker() as s:
        assert (await verify_chain(s)).ok


async def test_failed_payment_releases_the_hold(world):
    """SPEC: a failed payment releases its hold (wallet back where it was, no spend)."""
    pr_id, events = await executed(world, amount=12_013)  # magic amount: the bank declines
    for e in events:
        await world.deliver(e)
    body = await world.get(pr_id)
    assert body["state"] == "failed"
    assert body["execution"]["failure_code"] == "rail_declined"  # never the rail's own text
    assert await world.balances() == START
    assert await world.spent() == 0
    # And the budget comes back too: the release cancels the hold in "used".
    limits = (await world.http.get("/v1/limits", headers=world.agent_headers)).json()
    assert limits["budget"]["used_paise"] == 0


async def test_settled_money_keeps_counting_against_the_budget(world):
    pr_id, events = await executed(world)
    for e in events:
        await world.deliver(e)
    limits = (await world.http.get("/v1/limits", headers=world.agent_headers)).json()
    assert limits["budget"]["used_paise"] == 12_000


async def test_executing_twice_sends_once(world):
    await authorized(world)
    assert await world.execute() == 1
    assert await world.execute() == 0
    assert world.rail.create_calls == 1


async def test_blocked_and_pending_requests_never_reach_the_rail(world):
    await world.pay(22_000, key="pending")  # needs approval
    await world.pay(5_000, merchant="GadgetHub", key="blocked")  # not food
    assert await world.execute() == 0
    assert world.rail.create_calls == 0


async def test_approved_payment_executes(world):
    body = (await world.pay(22_000, key="big")).json()
    await world.admin("POST", f"/admin/approvals/{body['approval']['id']}/approve")
    assert await world.execute() == 1
    for e in world.rail.events_for(f"pr_{body['payment_request_id']}"):
        await world.deliver(e)
    assert (await world.get(body["payment_request_id"]))["state"] == "settled"
    assert await world.spent() == 22_000


async def test_approval_used_too_late_is_expired_by_the_worker_not_paid(world):
    body = (await world.pay(22_000, key="big")).json()
    await world.admin("POST", f"/admin/approvals/{body['approval']['id']}/approve")
    world.clock.advance(minutes=5)  # execution window closed before the worker got to it
    assert await world.execute() == 0
    assert world.rail.create_calls == 0
    assert (await world.get(body["payment_request_id"]))["state"] == "expired"
    assert await world.balances() == START


async def test_revoking_the_agent_stops_payments_not_yet_sent(world):
    """Found by running the real dev server: an authorized payment of an agent revoked
    afterwards was still executed. Revocation must stop money that hasn't left yet."""
    pr_id = await authorized(world)
    await world.admin("POST", f"/admin/agents/{world.agent_id}/revoke")
    assert await world.execute() == 0
    assert world.rail.create_calls == 0
    async with world.sessionmaker() as s:
        from app.payments.models import PaymentRequest

        pr = await s.get(PaymentRequest, pr_id)
    assert pr.state == "rejected" and pr.decision_reasons[-1]["rule"] == "agent.inactive"
    assert await world.balances() == START


async def test_revoking_the_agent_stops_an_approved_payment_too(world):
    body = (await world.pay(22_000, key="big")).json()
    await world.admin("POST", f"/admin/approvals/{body['approval']['id']}/approve")
    await world.admin("POST", f"/admin/agents/{world.agent_id}/revoke")
    assert await world.execute() == 0
    assert await world.balances() == START


# --- Duplicate and out-of-order webhooks ----------------------------------------------------


async def test_10_parallel_copies_of_the_same_webhook_settle_once(world):
    """SPEC: duplicate webhooks don't double-settle."""
    pr_id, (_, final) = await executed(world)
    responses = await asyncio.gather(*(world.deliver(final) for _ in range(10)))
    outcomes = sorted(r.json()["outcome"] for r in responses)
    assert all(r.status_code == 200 for r in responses)  # 200, so the rail stops retrying
    assert outcomes == ["applied"] + ["duplicate"] * 9
    assert await ledger_count(world, pr_id, "settle") == 1
    assert await world.spent() == 12_000


async def test_same_outcome_under_a_new_event_id_is_no_change(world):
    # Some rails re-send an outcome as a brand-new event (new id), so the id dedupe can't
    # catch it. The state machine does: settled → settled is "no change".
    pr_id, (_, final) = await executed(world)
    await world.deliver(final)
    body, headers = custom_event(world, pr_id, "succeeded", 12_000, "evt_resent")
    r = await world.deliver(None, body, headers)
    assert r.json()["outcome"] == "no_change"
    assert await ledger_count(world, pr_id, "settle") == 1


@pytest.mark.parametrize("order", list(itertools.permutations(["processing", "final", "dup"])))
async def test_every_delivery_order_ends_settled_once(world, order):
    """SPEC: out-of-order webhooks don't double-settle."""
    pr_id, (processing, final) = await executed(world)
    for name in order:
        await world.deliver({"processing": processing, "final": final, "dup": final}[name])
    assert (await world.get(pr_id))["state"] == "settled"
    assert await ledger_count(world, pr_id, "settle") == 1
    assert await world.balances() == {"wallet": 88_000, "wallet_held": 0}


@pytest.mark.parametrize("order", [("processing", "final"), ("final", "processing")])
async def test_failed_payment_in_any_order_releases_once(world, order):
    pr_id, (processing, final) = await executed(world, amount=12_013)
    for name in order:
        await world.deliver({"processing": processing, "final": final}[name])
    assert (await world.get(pr_id))["state"] == "failed"
    assert await ledger_count(world, pr_id, "release") == 1
    assert await world.balances() == START


async def test_contradicting_outcome_is_an_anomaly_and_moves_no_money(world):
    pr_id, (_, final) = await executed(world)
    await world.deliver(final)  # settled
    body, headers = custom_event(world, pr_id, "failed", 12_000, "evt_contradiction")
    r = await world.deliver(None, body, headers)
    assert r.status_code == 200 and r.json()["outcome"] == "anomaly"
    assert (await world.get(pr_id))["state"] == "settled"
    assert await ledger_count(world, pr_id, "release") == 0
    assert await world.spent() == 12_000
    async with world.sessionmaker() as s:
        row = await s.scalar(
            select(WebhookEvent).where(WebhookEvent.event_id == "evt_contradiction")
        )
    assert row.outcome == "anomaly" and "conflicting" in row.note


async def test_wrong_amount_is_an_anomaly(world):
    pr_id, _ = await executed(world)
    body, headers = custom_event(world, pr_id, "succeeded", 1_200, "evt_wrong_amount")
    assert (await world.deliver(None, body, headers)).json()["outcome"] == "anomaly"
    assert (await world.get(pr_id))["state"] == "executing"
    assert await world.spent() == 0


async def test_outcome_for_a_payment_we_never_executed_is_an_anomaly(world):
    pr_id = await authorized(world)  # authorized, but never sent to the rail
    body, headers = custom_event(world, pr_id, "succeeded", 12_000, "evt_early")
    assert (await world.deliver(None, body, headers)).json()["outcome"] == "anomaly"
    assert await world.spent() == 0


async def test_event_for_an_unknown_payment_is_recorded_not_applied(world):
    body, headers = custom_event(world, 424242, "succeeded", 100, "evt_unknown")
    r = await world.deliver(None, body, headers)
    assert r.status_code == 200 and r.json()["outcome"] == "unknown_payment"


# --- Signatures -----------------------------------------------------------------------------


async def test_tampered_body_is_rejected(world):
    pr_id, (_, final) = await executed(world)
    tampered = final.body.replace(b'"amount_paise":12000', b'"amount_paise":1')
    assert tampered != final.body
    assert (await world.deliver(final, body=tampered)).status_code == 401
    assert (await world.get(pr_id))["state"] == "executing"


@pytest.mark.parametrize(
    "headers",
    [{}, {SIGNATURE_HEADER: "t=1,v1=abc"}, {SIGNATURE_HEADER: "garbage"}],
    ids=["missing", "wrong", "malformed"],
)
async def test_bad_signatures_are_rejected(world, headers):
    pr_id, (_, final) = await executed(world)
    assert (await world.deliver(final, headers=headers)).status_code == 401
    assert await world.spent() == 0


async def test_signed_with_the_wrong_secret_is_rejected(world):
    pr_id, (_, final) = await executed(world)
    ts = int(world.clock.now.timestamp())
    forged = {SIGNATURE_HEADER: sign("attacker-secret", final.body, ts)}
    assert (await world.deliver(final, headers=forged)).status_code == 401


async def test_old_captured_webhook_cannot_be_replayed_later(world):
    pr_id, (_, final) = await executed(world)
    world.clock.advance(minutes=6)  # outside the 5-minute window
    assert (await world.deliver(final)).status_code == 401


async def test_signed_garbage_is_400_and_unknown_rail_is_404(world):
    ts = int(world.clock.now.timestamp())
    body = b'{"not": "an event"}'
    r = await world.deliver(None, body, {SIGNATURE_HEADER: sign(SIM_SECRET, body, ts)})
    assert r.status_code == 400
    r = await world.http.post("/webhooks/paypal", content=b"{}")
    assert r.status_code == 404


# --- Crashes, timeouts and the reconciler --------------------------------------------------


async def test_rail_timeout_after_creating_the_payment_settles_once_via_reconciler(world):
    """Worst case: the rail made the payment but our call timed out, and its webhooks were lost.
    The reconciler asks the rail (same idempotency key) instead of paying again."""
    world.rail.timeout_after_create = 1
    pr_id = await authorized(world)
    await world.execute()
    body = await world.get(pr_id)
    assert body["state"] == "executing" and body["execution"]["status"] == "created"

    assert await world.reconcile(quiet_for_s=60) == 0  # too recent: leave it alone
    world.clock.advance(minutes=2)
    assert await world.reconcile(quiet_for_s=60) == 1
    assert (await world.get(pr_id))["state"] == "settled"
    assert len(world.rail.payments) == 1  # exactly one real payment
    assert await world.spent() == 12_000


async def test_rail_never_got_the_call_reconciler_resends_with_same_key(world):
    world.rail.fail_before_create = 1
    pr_id = await authorized(world)
    await world.execute()
    assert len(world.rail.payments) == 0

    world.clock.advance(minutes=2)
    await world.reconcile(quiet_for_s=60)  # rail: "never seen it" → re-send, same key
    assert len(world.rail.payments) == 1
    assert (await world.get(pr_id))["state"] == "executing"  # re-sent; answer not in yet
    world.clock.advance(minutes=2)
    assert await world.reconcile(quiet_for_s=60) == 1
    assert (await world.get(pr_id))["state"] == "settled"
    assert world.rail.create_calls == 2 and len(world.rail.payments) == 1


async def test_webhook_arriving_before_we_saved_the_rail_reference_still_matches(world):
    world.rail.timeout_after_create = 1  # we never learn the rail's id from its reply
    pr_id = await authorized(world)
    await world.execute()
    for e in world.rail.events_for(f"pr_{pr_id}"):
        await world.deliver(e)  # matched by OUR reference, pr_<id>
    body = await world.get(pr_id)
    assert body["state"] == "settled"
    assert body["execution"]["provider_ref"] == rail_ref(world, pr_id)


async def test_webhook_and_reconciler_racing_settle_once(world):
    pr_id, (_, final) = await executed(world)
    world.clock.advance(minutes=2)
    await asyncio.gather(world.deliver(final), world.reconcile(quiet_for_s=60))
    assert await ledger_count(world, pr_id, "settle") == 1
    assert await world.spent() == 12_000


async def test_parallel_workers_never_send_a_payment_twice(world):
    for i in range(10):
        await authorized(world, amount=2_000, key=f"w{i}")
        world.clock.advance(minutes=16)  # keep the split rule out of this test
    sent = sum(await asyncio.gather(*(world.execute() for _ in range(4))))
    # Same agent for all 10, so workers that find the agent lock busy skip and retry on the
    # next tick (try-lock, never wait). Drain like the real loop would:
    while n := await world.execute():
        sent += n
    assert sent == 10
    assert world.rail.create_calls == 10 and len(world.rail.payments) == 10


async def test_whole_flow_with_the_real_background_worker(
    db_engine, sessionmaker, api_settings, clock
):
    """No manual steps: the in-app worker executes, the simulated rail calls our webhook
    endpoint by itself, and the payment settles."""
    import httpx

    from app.main import create_app
    from tests.conftest import build_world, flush_test_redis

    await flush_test_redis()
    settings = api_settings.model_copy(
        update={"worker_enabled": True, "worker_poll_s": 0.05, "sim_webhook_delay_s": 0}
    )
    app = create_app(settings, clock=clock)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as http,
    ):
        world = await build_world(sessionmaker, settings, clock, http)
        world.app = app
        ok = (await world.pay(12_000, key="auto")).json()["payment_request_id"]
        clock.advance(minutes=16)  # keep the split rule out of this test
        bad = (await world.pay(5_013, key="auto-fail")).json()["payment_request_id"]
        for _ in range(200):
            states = {(await world.get(ok))["state"], (await world.get(bad))["state"]}
            if states == {"settled", "failed"}:
                break
            await asyncio.sleep(0.05)
        assert (await world.get(ok))["state"] == "settled"
        assert (await world.get(bad))["state"] == "failed"
        assert await world.balances() == {"wallet": 88_000, "wallet_held": 0}
        assert await world.spent() == 12_000


# --- Code-review fixes (Phase 3) -------------------------------------------------------------


async def test_final_outcome_without_an_amount_is_an_anomaly(world):
    pr_id, _ = await executed(world)
    body, headers = custom_event(world, pr_id, "failed", None, "evt_no_amount")
    assert (await world.deliver(None, body, headers)).json()["outcome"] == "anomaly"
    assert (await world.get(pr_id))["state"] == "executing"
    assert await world.balances() == {"wallet": 88_000, "wallet_held": 12_000}


async def test_outcome_from_a_different_rail_is_an_anomaly(world):
    """A payment sent on one rail can't be settled or released by another rail's event."""
    from app.payments import execution
    from app.rails.base import RailStatus

    pr_id, _ = await executed(world)  # sent on the simulated rail
    async with world.sessionmaker() as s, s.begin():
        outcome, note = await execution.apply_rail_status(
            s,
            pr_id,
            RailStatus.FAILED,
            rail="razorpay",
            provider_ref=None,
            amount_paise=12_000,
            failure_reason="x",
            now=world.clock.now,
        )
    assert outcome.value == "anomaly" and "simulated" in note
    assert await world.balances() == {"wallet": 88_000, "wallet_held": 12_000}


async def test_one_poison_payment_does_not_stop_the_others(world):
    real_create = world.rail.create_payment

    async def flaky(**kw):
        if kw["amount_paise"] == 2_001:
            raise RuntimeError("unexpected bug for this one payment")
        return await real_create(**kw)

    world.rail.create_payment = flaky
    ids = [await authorized(world, amount=a, key=f"k{a}") for a in (2_000, 2_001, 2_002)]
    assert await world.execute() == 2
    assert len(world.rail.payments) == 2
    # The poison one was claimed (executing) but never sent; once the bug is gone the
    # reconciler sends it, with the same key.
    world.rail.create_payment = real_create
    world.clock.advance(minutes=2)
    await world.reconcile(quiet_for_s=60)
    assert len(world.rail.payments) == 3 and rail_ref(world, ids[1]) is not None


async def test_clock_is_read_per_payment_so_a_slow_rail_cannot_stretch_an_approval(world):
    """Two approved payments; the rail takes 6 minutes on the first. By the time the worker
    gets to the second, its 5-minute execution window has closed: it must expire, not pay."""
    from tests.conftest import DEMO_POLICY

    bigger = {**DEMO_POLICY, "budget": {**DEMO_POLICY["budget"], "amount_paise": 100_000}}
    r = await world.admin(
        "POST", "/admin/policies", json={"agent_id": world.agent_id, "policy": bigger}
    )
    await world.admin("POST", f"/admin/policies/{r.json()['policy_id']}/confirm")
    first = (await world.pay(16_000, key="a")).json()
    second = (await world.pay(17_000, key="b")).json()
    for b in (first, second):
        await world.admin("POST", f"/admin/approvals/{b['approval']['id']}/approve")

    real_create = world.rail.create_payment

    async def slow(**kw):
        world.clock.advance(minutes=6)
        return await real_create(**kw)

    world.rail.create_payment = slow
    assert await world.execute() == 1
    assert len(world.rail.payments) == 1
    async with world.sessionmaker() as s:
        from app.payments.models import PaymentRequest

        states = [
            (await s.get(PaymentRequest, b["payment_request_id"])).state for b in (first, second)
        ]
    assert states == ["executing", "expired"]


async def test_event_ids_stay_unique_across_a_rail_restart(world):
    from app.rails.simulated import SimulatedRail

    pr_id, events = await executed(world)
    restarted = SimulatedRail(secret=SIM_SECRET, clock=world.clock)
    await restarted.create_payment(
        reference="pr_999", amount_paise=100, merchant_id=1, idempotency_key="other"
    )
    old = {e.event_id for e in events}
    assert old.isdisjoint(e.event_id for e in restarted.outbox)


async def test_two_sweeps_at_once_expire_each_approval_once(world):
    from app.payments import service as payments

    await world.pay(22_000, key="big")
    world.clock.advance(minutes=16)
    counts = await asyncio.gather(
        payments.expire_due(world.sessionmaker, world.clock.now),
        payments.expire_due(world.sessionmaker, world.clock.now),
    )
    assert sum(counts) == 1
    assert await world.balances() == START
