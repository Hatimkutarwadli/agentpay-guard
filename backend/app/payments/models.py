from datetime import datetime
from enum import StrEnum

from sqlalchemy import (
    BigInteger,
    DateTime,
    Float,
    ForeignKey,
    Identity,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class RequestState(StrEnum):
    BLOCKED = "blocked"  # policy said no; no money held
    PENDING_APPROVAL = "pending_approval"  # money held, waiting for the user
    AUTHORIZED = "authorized"  # money held, cleared to execute (allowed or approved)
    REJECTED = "rejected"  # user said no (or the re-check at approval failed); hold released
    EXPIRED = "expired"  # nobody decided in time, or approval not used in time; hold released
    EXECUTING = "executing"  # handed to a payment rail; waiting for its answer
    SETTLED = "settled"  # the rail confirmed it: money moved from held to spent (final)
    FAILED = "failed"  # the rail said no: hold released, wallet back where it was (final)


class AttemptStatus(StrEnum):
    CREATED = "created"  # row written; the rail may or may not have been called yet
    SUBMITTED = "submitted"  # the rail accepted it and gave us its reference
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class WebhookOutcome(StrEnum):
    APPLIED = "applied"  # changed the payment's state
    NO_CHANGE = "no_change"  # valid but nothing to do (e.g. a late "processing" event)
    ANOMALY = "anomaly"  # contradicts what we know (e.g. "failed" after "settled"); needs a human
    UNKNOWN_PAYMENT = "unknown_payment"  # refers to a payment we don't have


class ApprovalStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    EXPIRED = "expired"
    CONSUMED = "consumed"  # used to start execution; can't be used twice


class PaymentRequest(Base):
    __tablename__ = "payment_requests"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    agent_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("agents.id"), index=True)
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"))
    # No foreign key on purpose: an agent may name a merchant we don't know, and that must
    # be recorded (and blocked), not rejected as a database error.
    merchant_id: Mapped[int] = mapped_column(BigInteger)
    amount_paise: Mapped[int] = mapped_column(BigInteger)
    # UNTRUSTED text from the agent. Stored for the human to read; never evaluated.
    purpose: Mapped[str] = mapped_column(Text)
    idempotency_key: Mapped[str] = mapped_column(Text)
    request_hash: Mapped[str] = mapped_column(String(64))
    policy_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("policies.id"))
    decision: Mapped[str] = mapped_column(Text)
    decision_reasons: Mapped[list] = mapped_column(JSONB)
    state: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Approval(Base):
    __tablename__ = "approvals"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    payment_request_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("payment_requests.id"), unique=True
    )
    status: Mapped[str] = mapped_column(Text)
    decided_by: Mapped[str | None] = mapped_column(Text)  # user | model | system
    # Phase 8 (Approval Predictor): the score, which model gave it, and the facts it saw.
    # model_facts is stored for every pending approval, even with the predictor off.
    model_score: Mapped[float | None] = mapped_column(Float)
    model_version: Mapped[str | None] = mapped_column(Text)
    model_facts: Mapped[dict | None] = mapped_column(JSONB)
    note: Mapped[str | None] = mapped_column(Text)  # why, e.g. "re-check failed: ..."
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))  # decide before this
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    execute_before: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class PaymentAttempt(Base):
    """One attempt to move the money on a rail, for one payment request.

    Written *before* the rail is called, in the same transaction that marks the request
    `executing`. So if we crash right after calling the rail, the reconciler still knows a
    call may have happened and can ask the rail (using the same idempotency key) instead of
    paying again.
    """

    __tablename__ = "payment_attempts"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    payment_request_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("payment_requests.id"), unique=True
    )
    rail: Mapped[str] = mapped_column(Text)
    idempotency_key: Mapped[str] = mapped_column(Text, unique=True)  # sent to the rail
    provider_ref: Mapped[str | None] = mapped_column(Text)  # the rail's id for the payment
    status: Mapped[str] = mapped_column(Text)
    last_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class WebhookEvent(Base):
    """Every verified webhook we received, once. UNIQUE(rail, event_id) makes duplicates no-ops."""

    __tablename__ = "webhook_events"
    __table_args__ = (UniqueConstraint("rail", "event_id", name="uq_webhook_events_rail_event"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    rail: Mapped[str] = mapped_column(Text)
    event_id: Mapped[str] = mapped_column(Text)
    event_type: Mapped[str] = mapped_column(Text)
    # No foreign key: a (signed) event may name a payment we don't have; we record it anyway.
    payment_request_id: Mapped[int | None] = mapped_column(BigInteger, index=True)
    payload: Mapped[dict] = mapped_column(JSONB)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    outcome: Mapped[str | None] = mapped_column(Text)
    note: Mapped[str | None] = mapped_column(Text)
