"""RazorpayTestRail: pays merchants through RazorpayX Payouts, in TEST MODE ONLY.

Why Payouts and not Orders/Payments: those APIs are for a business *collecting* money from a
customer. We need the opposite, sending money *to* a merchant, which is what Payouts does. It
also has a built-in idempotency header (`X-Payout-Idempotency`), which is exactly the
guarantee our rail interface needs.

Field names follow Razorpay's public Payouts docs; check them against the current docs before
a live test-mode run. The tests use a fake Razorpay server (httpx.MockTransport), so no network
or keys are needed to run them.

Safety (CLAUDE.md rule 6, no real money): the constructor refuses any key that isn't a test key.
"""

import hmac
import json

import httpx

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

# Razorpay payout statuses → ours. "reversed" means it was processed and then bounced back;
# arriving after "processed" it's a contradiction, which our state machine logs as an anomaly
# for a human (a refund flow would be the proper fix, out of scope).
_STATUS = {
    "processed": RailStatus.SUCCEEDED,
    "failed": RailStatus.FAILED,
    "rejected": RailStatus.FAILED,
    "cancelled": RailStatus.FAILED,
    "reversed": RailStatus.FAILED,
}


def _status(raw: str) -> RailStatus:
    # queued / pending / processing / scheduled → still in flight.
    return _STATUS.get(raw, RailStatus.PROCESSING)


def _to_payment(payout: object) -> RailPayment:
    # A response we can't read is treated like "couldn't reach the rail": we don't know what
    # happened, so the reconciler asks again later. It must never crash the worker.
    try:
        details = payout.get("status_details") or {}
        amount = payout["amount"]
        if type(amount) is not int:
            raise TypeError("amount is not an integer")
        return RailPayment(
            provider_ref=str(payout["id"]),
            status=_status(payout["status"]),
            amount_paise=amount,
            failure_reason=details.get("description") or payout.get("failure_reason"),
        )
    except (AttributeError, KeyError, TypeError) as exc:
        raise RailError(f"unexpected razorpay response: {type(exc).__name__}") from None


class RazorpayTestRail:
    name = "razorpay"

    def __init__(
        self,
        *,
        key_id: str,
        key_secret: str,
        account_number: str,
        fund_account_id: str,
        http: httpx.AsyncClient,
    ):
        if not key_id.startswith("rzp_test_"):
            raise ValueError("refusing to start: Razorpay key is not a test-mode key (rzp_test_…)")
        self._auth = httpx.BasicAuth(key_id, key_secret)
        self._account_number = account_number
        self._fund_account_id = fund_account_id
        self._http = http

    async def create_payment(
        self, *, reference: str, amount_paise: int, merchant_id: int, idempotency_key: str
    ) -> RailPayment:
        body = {
            "account_number": self._account_number,
            "fund_account_id": self._fund_account_id,  # demo: one test fund account for all
            "amount": amount_paise,
            "currency": "INR",
            "mode": "UPI",
            "purpose": "payout",
            "queue_if_low_balance": True,
            "reference_id": reference,
            "narration": "AgentPay Guard",
            "notes": {"merchant_id": str(merchant_id)},
        }
        r = await self._request(
            "POST",
            "/v1/payouts",
            json=body,
            headers={"X-Payout-Idempotency": idempotency_key},
        )
        return _to_payment(r)

    async def get_payment(self, *, reference: str, idempotency_key: str) -> RailPayment | None:
        r = await self._request(
            "GET",
            "/v1/payouts",
            params={"account_number": self._account_number, "reference_id": reference},
        )
        items = r.get("items") if isinstance(r, dict) else None
        items = items or []
        return _to_payment(items[0]) if items else None

    async def aclose(self) -> None:
        await self._http.aclose()

    async def _request(self, method: str, url: str, **kwargs) -> dict:
        try:
            r = await self._http.request(method, url, auth=self._auth, **kwargs)
        except httpx.HTTPError as exc:
            raise RailError(f"razorpay unreachable: {type(exc).__name__}") from None
        if r.status_code >= 400:
            # Don't echo request details (they include the account number) into logs.
            raise RailError(f"razorpay returned HTTP {r.status_code}")
        try:
            return r.json()
        except ValueError:
            raise RailError("razorpay returned a non-JSON body") from None


class RazorpayWebhookVerifier:
    """Razorpay signs the raw body: X-Razorpay-Signature = hex(HMAC-SHA256(webhook_secret, body)).

    Unlike our simulated rail, the signature has no timestamp, so an old event can't be
    rejected by age. Replays are still harmless: the event id is deduplicated, and the
    payment state machine ignores outcomes that were already applied.
    """

    rail = "razorpay"

    def __init__(self, secret: str):
        self._secret = secret

    def verify(self, body: bytes, headers: dict[str, str], now_ts: float) -> WebhookEvent:
        given = headers.get("x-razorpay-signature", "")
        expected = hmac_sha256_hex(self._secret, body)
        if not given or not hmac.compare_digest(expected.encode(), given.encode()):
            raise InvalidWebhook("signature mismatch")
        try:
            payload = json.loads(body)
            event_type = str(payload["event"])
            if not event_type.startswith("payout."):
                raise ValueError(f"unsupported event {event_type}")
            payout = payload["payload"]["payout"]["entity"]
            amount = payout.get("amount")
            if amount is not None and type(amount) is not int:
                raise ValueError("amount must be an integer")
            event_id = headers.get("x-razorpay-event-id") or f"{event_type}:{payout['id']}"
            details = payout.get("status_details") or {}
            return WebhookEvent(
                event_id=event_id,
                event_type=event_type,
                payment_request_id=parse_reference(payout.get("reference_id")),
                provider_ref=payout["id"],
                status=_status(payout["status"]),
                amount_paise=amount,
                failure_reason=details.get("description") or payout.get("failure_reason"),
                payload=payload,
            )
        except (ValueError, KeyError, TypeError) as exc:
            raise MalformedWebhook(f"unexpected webhook body: {exc}") from None
