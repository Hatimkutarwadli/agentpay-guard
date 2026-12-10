"""Payment rails: build the configured rail and the webhook verifiers from settings."""

from collections.abc import Callable
from datetime import datetime

import httpx

from app.config import Settings
from app.rails.base import Rail, WebhookVerifier
from app.rails.razorpay import RazorpayTestRail, RazorpayWebhookVerifier
from app.rails.simulated import Sender, SimulatedRail, SimulatedWebhookVerifier


def razorpay_configured(settings: Settings) -> bool:
    return all(
        (
            settings.razorpay_key_id,
            settings.razorpay_key_secret,
            settings.razorpay_account_number,
            settings.razorpay_fund_account_id,
        )
    )


def build_rail(
    settings: Settings,
    clock: Callable[[], datetime],
    *,
    sender: Sender | None,
    razorpay_http: httpx.AsyncClient | None = None,
) -> Rail:
    if settings.payment_rail == "simulated":
        return SimulatedRail(
            secret=settings.sim_webhook_secret,
            clock=clock,
            sender=sender,
            auto_deliver=sender is not None,
            delay_s=settings.sim_webhook_delay_s,
        )
    if settings.payment_rail == "razorpay":
        if not razorpay_configured(settings):
            raise ValueError("payment_rail=razorpay but the RAZORPAY_* settings are missing")
        return RazorpayTestRail(
            key_id=settings.razorpay_key_id,
            key_secret=settings.razorpay_key_secret,
            account_number=settings.razorpay_account_number,
            fund_account_id=settings.razorpay_fund_account_id,
            http=razorpay_http
            or httpx.AsyncClient(base_url=settings.razorpay_base_url, timeout=10),
        )
    raise ValueError(f"unknown payment_rail {settings.payment_rail!r}")


def build_verifiers(settings: Settings) -> dict[str, WebhookVerifier]:
    """Only the ACTIVE rail gets a webhook endpoint. Otherwise anyone who knows the simulated
    rail's (dev) secret could post a fake "failed" for a real Razorpay payout and release its
    hold while the money is actually leaving (code review finding). The state machine also
    rejects events from a rail the payment wasn't sent on, as a second layer."""
    if settings.payment_rail == "simulated":
        return {
            "simulated": SimulatedWebhookVerifier(
                settings.sim_webhook_secret, settings.webhook_tolerance_s
            )
        }
    if settings.payment_rail == "razorpay" and settings.razorpay_webhook_secret:
        return {"razorpay": RazorpayWebhookVerifier(settings.razorpay_webhook_secret)}
    return {}
