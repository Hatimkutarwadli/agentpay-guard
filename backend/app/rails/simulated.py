"""SimulatedRail: a fake payment network that behaves like a real one, including its flaws.

  * Every payment gets a "processing" webhook and then a final "succeeded"/"failed" webhook,
    each signed with HMAC-SHA256 (Stripe-style header: `t=<unix time>,v1=<hex>`).
  * Magic amounts, like test card numbers: an amount whose last two digits are 13 paise
    (₹x.13) fails with "declined by the bank (simulated)". Everything else succeeds.
  * Failure injection for tests: `fail_before_create` (the rail never got the call) and
    `timeout_after_create` (the rail made the payment but our call timed out: the worst case).

In the app, webhooks are delivered automatically after `delay_s` to our own webhook endpoint.
In tests, `auto_deliver=False` and the test posts events from `outbox` itself, in any order,
as many times as it likes.

State lives in memory, so it's lost on restart: fine for a simulation, and the reconciler
handles "the rail has never heard of this payment" by re-sending with the same key.
"""

import asyncio
import contextlib
import hmac
import json
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime

from app.rails.base import (
    InvalidWebhook,
    MalformedWebhook,
    RailError,
    RailPayment,
    RailStatus,
    WebhookEvent,
    hmac_sha256_hex,
    parse_reference,
)

SIGNATURE_HEADER = "sim-signature"
FAIL_SUFFIX = 13  # amount_paise % 100 == 13 → the payment fails

Sender = Callable[[bytes, dict[str, str]], Awaitable[object]]


@dataclass(frozen=True)
class SignedEvent:
    event_id: str
    event_type: str
    reference: str
    body: bytes
    headers: dict[str, str]


@dataclass
class _SimPayment:
    provider_ref: str
    reference: str
    amount_paise: int
    status: RailStatus
    failure_reason: str | None


def sign(secret: str, body: bytes, ts: int) -> str:
    return f"t={ts},v1={hmac_sha256_hex(secret, f'{ts}.'.encode() + body)}"


@dataclass
class SimulatedRail:
    secret: str
    clock: Callable[[], datetime]
    sender: Sender | None = None
    auto_deliver: bool = False
    delay_s: float = 1.0
    name: str = "simulated"

    # Failure injection: how many upcoming create_payment calls should misbehave.
    fail_before_create: int = 0
    timeout_after_create: int = 0

    payments: dict[str, _SimPayment] = field(default_factory=dict)  # by idempotency key
    outbox: list[SignedEvent] = field(default_factory=list)
    create_calls: int = 0
    _tasks: set[asyncio.Task] = field(default_factory=set)

    async def create_payment(
        self, *, reference: str, amount_paise: int, merchant_id: int, idempotency_key: str
    ) -> RailPayment:
        self.create_calls += 1
        if self.fail_before_create > 0:
            self.fail_before_create -= 1
            raise RailError("simulated: connection refused (payment not created)")

        existing = self.payments.get(idempotency_key)
        if existing is None:
            failed = amount_paise % 100 == FAIL_SUFFIX
            existing = _SimPayment(
                provider_ref=f"sim_pay_{uuid.uuid4().hex[:16]}",
                reference=reference,
                amount_paise=amount_paise,
                status=RailStatus.FAILED if failed else RailStatus.SUCCEEDED,
                failure_reason="declined by the bank (simulated)" if failed else None,
            )
            self.payments[idempotency_key] = existing
            events = [
                self._event(existing, RailStatus.PROCESSING),
                self._event(existing, existing.status),
            ]
            self.outbox.extend(events)
            if self.auto_deliver and self.sender is not None:
                task = asyncio.create_task(self._deliver_later(events))
                self._tasks.add(task)
                task.add_done_callback(self._tasks.discard)

        if self.timeout_after_create > 0:
            self.timeout_after_create -= 1
            raise RailError("simulated: timed out waiting for the rail (payment WAS created)")
        # Like a real rail, the first answer is "processing"; the result comes by webhook.
        return RailPayment(existing.provider_ref, RailStatus.PROCESSING, existing.amount_paise)

    async def get_payment(self, *, reference: str, idempotency_key: str) -> RailPayment | None:
        p = self.payments.get(idempotency_key)
        if p is None:
            return None
        return RailPayment(p.provider_ref, p.status, p.amount_paise, p.failure_reason)

    def events_for(self, reference: str) -> list[SignedEvent]:
        return [e for e in self.outbox if e.reference == reference]

    def _event(self, p: _SimPayment, status: RailStatus) -> SignedEvent:
        # Random ids, not a counter: a counter restarts at 1 after a restart and the new events
        # would collide with stored ones and be dropped as "duplicates" (code review finding).
        event_id = f"evt_sim_{uuid.uuid4().hex}"
        ts = int(self.clock().timestamp())
        payload = {
            "id": event_id,
            "type": f"payment.{status.value}",
            "created": ts,
            "data": {
                "payment_id": p.provider_ref,
                "reference": p.reference,
                "amount_paise": p.amount_paise,
                "status": status.value,
                "failure_reason": p.failure_reason if status is RailStatus.FAILED else None,
            },
        }
        body = json.dumps(payload, separators=(",", ":")).encode()
        headers = {
            SIGNATURE_HEADER: sign(self.secret, body, ts),
            "content-type": "application/json",
        }
        return SignedEvent(event_id, payload["type"], p.reference, body, headers)

    async def _deliver_later(self, events: list[SignedEvent]) -> None:
        await asyncio.sleep(self.delay_s)
        for e in events:
            # A failed delivery is fine: the reconciler will ask the rail directly later.
            with contextlib.suppress(Exception):
                await self.sender(e.body, e.headers)

    async def aclose(self) -> None:
        tasks = list(self._tasks)
        for t in tasks:
            t.cancel()
        # Wait for them to finish cancelling before the app closes the DB pool underneath.
        await asyncio.gather(*tasks, return_exceptions=True)


@dataclass(frozen=True)
class SimulatedWebhookVerifier:
    secret: str
    tolerance_s: int
    rail: str = "simulated"

    def verify(self, body: bytes, headers: dict[str, str], now_ts: float) -> WebhookEvent:
        header = headers.get(SIGNATURE_HEADER, "")
        parts = dict(p.split("=", 1) for p in header.split(",") if "=" in p)
        try:
            ts = int(parts["t"])
            given = parts["v1"]
        except (KeyError, ValueError):
            raise InvalidWebhook("missing or malformed signature header") from None
        # The timestamp is inside the signed message, so it can't be changed without breaking
        # the signature. Rejecting old timestamps stops someone replaying a captured event
        # days later; within the window, the event-id dedupe stops replays.
        if abs(now_ts - ts) > self.tolerance_s:
            raise InvalidWebhook("timestamp outside the allowed window")
        expected = hmac_sha256_hex(self.secret, f"{ts}.".encode() + body)
        if not hmac.compare_digest(expected.encode(), given.encode()):
            raise InvalidWebhook("signature mismatch")

        try:
            payload = json.loads(body)
            data = payload["data"]
            amount = data.get("amount_paise")
            if amount is not None and (type(amount) is not int):
                raise ValueError("amount_paise must be an integer")
            return WebhookEvent(
                event_id=str(payload["id"]),
                event_type=str(payload["type"]),
                payment_request_id=parse_reference(data.get("reference")),
                provider_ref=data.get("payment_id"),
                status=RailStatus(data["status"]),
                amount_paise=amount,
                failure_reason=data.get("failure_reason"),
                payload=payload,
            )
        except (ValueError, KeyError, TypeError) as exc:
            raise MalformedWebhook(f"unexpected webhook body: {exc}") from None
