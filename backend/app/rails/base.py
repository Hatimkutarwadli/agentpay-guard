"""The interface every payment rail implements, and webhook signature helpers.

A *rail* is whatever actually moves the money (a bank, UPI, Razorpay). Our code only talks to
this interface, so the simulated rail and the Razorpay adapter are interchangeable.

The contract a rail must honour:
  * `create_payment` is idempotent on `idempotency_key`: calling it twice with the same key
    returns the same payment, never a second one. That's what makes retries after a timeout safe.
  * `reference` is OUR id for the payment ("pr_<payment_request_id>"). The rail echoes it in
    webhooks, so we can match a webhook even if it arrives before we saved the rail's own id.
"""

import hashlib
import hmac
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol


class RailStatus(StrEnum):
    PROCESSING = "processing"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


TERMINAL = {RailStatus.SUCCEEDED, RailStatus.FAILED}


class RailError(Exception):
    """The rail couldn't be reached or answered with an error. We don't know whether the
    payment was created, so the caller must not assume either way (the reconciler asks later)."""


class InvalidWebhook(Exception):
    """Bad or missing signature, or a timestamp outside the allowed window → HTTP 401."""


class MalformedWebhook(Exception):
    """Correctly signed, but the body isn't what we expect → HTTP 400."""


@dataclass(frozen=True)
class RailPayment:
    provider_ref: str
    status: RailStatus
    amount_paise: int
    failure_reason: str | None = None


@dataclass(frozen=True)
class WebhookEvent:
    event_id: str
    event_type: str
    payment_request_id: int | None  # parsed from our reference; None if it isn't one of ours
    provider_ref: str | None
    status: RailStatus
    amount_paise: int | None
    failure_reason: str | None
    payload: dict


def reference_for(payment_request_id: int) -> str:
    return f"pr_{payment_request_id}"


def parse_reference(reference: object) -> int | None:
    if isinstance(reference, str) and reference.startswith("pr_") and reference[3:].isdigit():
        return int(reference[3:])
    return None


def hmac_sha256_hex(secret: str, message: bytes) -> str:
    return hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()


class Rail(Protocol):
    name: str

    async def create_payment(
        self, *, reference: str, amount_paise: int, merchant_id: int, idempotency_key: str
    ) -> RailPayment: ...

    async def get_payment(self, *, reference: str, idempotency_key: str) -> RailPayment | None:
        """None means the rail has never seen this payment."""
        ...


class WebhookVerifier(Protocol):
    rail: str

    def verify(self, body: bytes, headers: dict[str, str], now_ts: float) -> WebhookEvent:
        """Check the signature on the *raw* body, then parse it. Raises InvalidWebhook or
        MalformedWebhook."""
        ...
