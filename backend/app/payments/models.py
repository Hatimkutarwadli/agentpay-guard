from datetime import datetime
from enum import StrEnum

from sqlalchemy import BigInteger, DateTime, Float, ForeignKey, Identity, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class RequestState(StrEnum):
    BLOCKED = "blocked"  # policy said no; no money held
    PENDING_APPROVAL = "pending_approval"  # money held, waiting for the user
    AUTHORIZED = "authorized"  # money held, cleared to execute (allowed or approved)
    REJECTED = "rejected"  # user said no (or the re-check at approval failed); hold released
    EXPIRED = "expired"  # nobody decided in time, or approval not used in time; hold released
    EXECUTING = "executing"  # handed to a payment rail (Phase 3 continues from here)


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
    decided_by: Mapped[str | None] = mapped_column(Text)  # user | model (Phase 8) | system
    model_score: Mapped[float | None] = mapped_column(Float)  # Phase 8
    note: Mapped[str | None] = mapped_column(Text)  # why, e.g. "re-check failed: ..."
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))  # decide before this
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    execute_before: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
