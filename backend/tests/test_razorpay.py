"""RazorpayTestRail against a fake Razorpay server (httpx.MockTransport): no network, no keys."""

import base64
import json

import httpx
import pytest

from app.rails.base import InvalidWebhook, MalformedWebhook, RailError, RailStatus, hmac_sha256_hex
from app.rails.razorpay import RazorpayTestRail, RazorpayWebhookVerifier

KEY_ID, KEY_SECRET, WEBHOOK_SECRET = "rzp_test_abc123", "test-secret", "rzp-webhook-secret"


class FakeRazorpay:
    """Just enough of the Payouts API: create (idempotent on the header) and list by reference."""

    def __init__(self, status="processing", fail_with: int | None = None):
        self.status = status
        self.fail_with = fail_with
        self.by_key: dict[str, dict] = {}
        self.requests: list[httpx.Request] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        expected = "Basic " + base64.b64encode(f"{KEY_ID}:{KEY_SECRET}".encode()).decode()
        if request.headers.get("authorization") != expected:
            return httpx.Response(401, json={"error": {"description": "auth failed"}})
        if self.fail_with:
            return httpx.Response(self.fail_with, json={"error": {"description": "boom"}})
        if request.method == "POST" and request.url.path == "/v1/payouts":
            key = request.headers["x-payout-idempotency"]
            body = json.loads(request.content)
            if key not in self.by_key:
                self.by_key[key] = {
                    "id": f"pout_{len(self.by_key) + 1}",
                    "entity": "payout",
                    "amount": body["amount"],
                    "status": self.status,
                    "reference_id": body["reference_id"],
                }
            return httpx.Response(200, json=self.by_key[key])
        if request.method == "GET" and request.url.path == "/v1/payouts":
            ref = request.url.params["reference_id"]
            items = [p for p in self.by_key.values() if p["reference_id"] == ref]
            return httpx.Response(
                200, json={"entity": "collection", "count": len(items), "items": items}
            )
        return httpx.Response(404)


def make_rail(fake: FakeRazorpay, key_id: str = KEY_ID) -> RazorpayTestRail:
    http = httpx.AsyncClient(
        transport=httpx.MockTransport(fake.handler), base_url="https://api.razorpay.com"
    )
    return RazorpayTestRail(
        key_id=key_id,
        key_secret=KEY_SECRET,
        account_number="7878780080316316",
        fund_account_id="fa_test_1",
        http=http,
    )


def payout_webhook(status: str, amount: int = 12_000, ref: str = "pr_1", event_id="evt_1"):
    body = json.dumps(
        {
            "entity": "event",
            "event": f"payout.{status}",
            "payload": {
                "payout": {
                    "entity": {
                        "id": "pout_1",
                        "amount": amount,
                        "status": status,
                        "reference_id": ref,
                    }
                }
            },
        }
    ).encode()
    headers = {
        "x-razorpay-signature": hmac_sha256_hex(WEBHOOK_SECRET, body),
        "x-razorpay-event-id": event_id,
    }
    return body, headers


async def test_live_keys_are_refused():
    """CLAUDE.md rule 6: no real money, enforced in code."""
    with pytest.raises(ValueError, match="test-mode"):
        make_rail(FakeRazorpay(), key_id="rzp_live_abc123")


async def test_create_payout_is_idempotent_and_sends_our_reference():
    fake = FakeRazorpay()
    rail = make_rail(fake)
    first = await rail.create_payment(
        reference="pr_7", amount_paise=12_000, merchant_id=1, idempotency_key="pr:7:attempt"
    )
    again = await rail.create_payment(
        reference="pr_7", amount_paise=12_000, merchant_id=1, idempotency_key="pr:7:attempt"
    )
    assert first == again and first.status is RailStatus.PROCESSING
    assert len(fake.by_key) == 1  # one payout, however many times we ask
    sent = json.loads(fake.requests[0].content)
    assert (sent["amount"], sent["currency"], sent["reference_id"]) == (12_000, "INR", "pr_7")
    assert fake.requests[0].headers["x-payout-idempotency"] == "pr:7:attempt"


@pytest.mark.parametrize(
    "raw, ours",
    [
        ("processed", RailStatus.SUCCEEDED),
        ("failed", RailStatus.FAILED),
        ("reversed", RailStatus.FAILED),
        ("queued", RailStatus.PROCESSING),
        ("processing", RailStatus.PROCESSING),
    ],
)
async def test_get_payment_maps_statuses(raw, ours):
    fake = FakeRazorpay(status=raw)
    rail = make_rail(fake)
    await rail.create_payment(
        reference="pr_1", amount_paise=500, merchant_id=1, idempotency_key="k"
    )
    found = await rail.get_payment(reference="pr_1", idempotency_key="k")
    assert found.status is ours


async def test_unknown_payment_is_none():
    rail = make_rail(FakeRazorpay())
    assert await rail.get_payment(reference="pr_404", idempotency_key="k") is None


@pytest.mark.parametrize("code", [400, 500, 503])
async def test_http_errors_become_rail_errors_without_leaking_details(code):
    rail = make_rail(FakeRazorpay(fail_with=code))
    with pytest.raises(RailError) as exc:
        await rail.create_payment(
            reference="pr_1", amount_paise=1, merchant_id=1, idempotency_key="k"
        )
    assert str(code) in str(exc.value) and KEY_SECRET not in str(exc.value)


async def test_network_failure_is_a_rail_error():
    def down(request):
        raise httpx.ConnectError("no route to host")

    http = httpx.AsyncClient(transport=httpx.MockTransport(down), base_url="https://x")
    rail = RazorpayTestRail(
        key_id=KEY_ID, key_secret=KEY_SECRET, account_number="1", fund_account_id="fa", http=http
    )
    with pytest.raises(RailError):
        await rail.get_payment(reference="pr_1", idempotency_key="k")


def test_webhook_signature_verification():
    v = RazorpayWebhookVerifier(WEBHOOK_SECRET)
    body, headers = payout_webhook("processed")
    event = v.verify(body, headers, 0)
    assert (event.payment_request_id, event.status, event.amount_paise, event.event_id) == (
        1,
        RailStatus.SUCCEEDED,
        12_000,
        "evt_1",
    )
    with pytest.raises(InvalidWebhook):
        v.verify(body + b" ", headers, 0)
    with pytest.raises(InvalidWebhook):
        v.verify(body, {}, 0)


def test_webhook_with_unexpected_content_is_malformed():
    v = RazorpayWebhookVerifier(WEBHOOK_SECRET)
    for body in (
        json.dumps({"event": "order.paid", "payload": {}}).encode(),
        payout_webhook("processed", amount=120.5)[0],
    ):
        headers = {"x-razorpay-signature": hmac_sha256_hex(WEBHOOK_SECRET, body)}
        with pytest.raises(MalformedWebhook):
            v.verify(body, headers, 0)


async def test_end_to_end_through_the_app_with_razorpay(
    db_engine, sessionmaker, api_settings, clock
):
    """Payment request → worker sends a payout → Razorpay webhook → settled."""
    from app.main import create_app
    from tests.conftest import build_world, flush_test_redis

    await flush_test_redis()
    settings = api_settings.model_copy(
        update={
            "payment_rail": "razorpay",
            "razorpay_key_id": KEY_ID,
            "razorpay_key_secret": KEY_SECRET,
            "razorpay_account_number": "7878780080316316",
            "razorpay_fund_account_id": "fa_test_1",
            "razorpay_webhook_secret": WEBHOOK_SECRET,
        }
    )
    app = create_app(settings, clock=clock)
    fake = FakeRazorpay()
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as http,
    ):
        await app.state.rail.aclose()
        app.state.rail = make_rail(fake)  # same rail, but talking to the fake server
        world = await build_world(sessionmaker, settings, clock, http)
        world.app = app
        pr_id = (await world.pay(12_000, key="rzp")).json()["payment_request_id"]
        assert await world.execute() == 1
        assert len(fake.by_key) == 1

        body, headers = payout_webhook("processed", ref=f"pr_{pr_id}", event_id="evt_rzp_1")
        r = await http.post("/webhooks/razorpay", content=body, headers=headers)
        assert r.json()["outcome"] == "applied"
        r = await http.post("/webhooks/razorpay", content=body, headers=headers)
        assert r.json()["outcome"] == "duplicate"
        assert (await world.get(pr_id))["state"] == "settled"
        assert await world.spent() == 12_000
        # Only the active rail has a webhook endpoint: with Razorpay live, the simulated
        # rail's endpoint (whose dev secret is public) doesn't exist at all.
        r = await http.post("/webhooks/simulated", content=b"{}")
        assert r.status_code == 404


def test_garbled_razorpay_response_is_a_rail_error_not_a_crash():
    from app.rails.razorpay import _to_payment

    for bad in ({"id": "pout_1"}, {"id": "p", "status": "processed", "amount": "120"}, None, []):
        with pytest.raises(RailError):
            _to_payment(bad)


def test_default_secrets_are_refused_outside_dev():
    from app.config import Settings

    with pytest.raises(ValueError, match="ADMIN_API_KEY"):
        Settings(app_env="prod")
    Settings(app_env="prod", admin_api_key="long-random-1", sim_webhook_secret="long-random-2")
