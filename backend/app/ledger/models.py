"""Ledger tables. The matching DDL (plus triggers) lives in migration 0002_ledger.

There is deliberately **no balance column** anywhere: a balance is always the sum of
postings, so it can never drift out of sync with the history that produced it.
"""

from datetime import date, datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Identity,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    name: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Account(Base):
    __tablename__ = "accounts"
    __table_args__ = (
        UniqueConstraint("user_id", "code", name="uq_accounts_user_code"),
        CheckConstraint(
            "type IN ('asset','liability','equity','expense','income')", name="ck_accounts_type"
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"), index=True)
    code: Mapped[str] = mapped_column(Text)
    type: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class JournalEntry(Base):
    __tablename__ = "journal_entries"
    __table_args__ = (
        CheckConstraint("seq >= 1", name="ck_journal_entries_seq_positive"),
        CheckConstraint(
            "kind IN ('funding','hold','settle','release','reversal')",
            name="ck_journal_entries_kind",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    # Gapless position in the chain, assigned under the ledger lock (not a sequence).
    seq: Mapped[int] = mapped_column(BigInteger, unique=True)
    idempotency_key: Mapped[str] = mapped_column(Text, unique=True)
    request_hash: Mapped[str] = mapped_column(String(64))
    kind: Mapped[str] = mapped_column(Text)
    # UNIQUE: an entry can be reversed at most once.
    reverses_entry_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("journal_entries.id"), unique=True
    )
    # Which payment request this hold/settle/release belongs to (hashed; added in 0003).
    payment_request_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("payment_requests.id"), index=True
    )
    # Set by the application (not a DB default) so the hashed value == the stored value.
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    prev_hash: Mapped[str] = mapped_column(String(64))
    entry_hash: Mapped[str] = mapped_column(String(64), unique=True)

    postings: Mapped[list["Posting"]] = relationship(
        back_populates="entry", order_by="Posting.id", lazy="raise"
    )


class Posting(Base):
    __tablename__ = "postings"
    __table_args__ = (
        CheckConstraint("amount_paise > 0", name="ck_postings_amount_positive"),
        CheckConstraint("direction IN ('debit','credit')", name="ck_postings_direction"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    journal_entry_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("journal_entries.id"), index=True
    )
    account_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("accounts.id"), index=True)
    amount_paise: Mapped[int] = mapped_column(BigInteger)
    direction: Mapped[str] = mapped_column(Text)

    entry: Mapped[JournalEntry] = relationship(back_populates="postings", lazy="raise")


class DailyAnchor(Base):
    """End-of-day fingerprint of the chain: 'at the end of this day, entry #last_seq had
    hash root_hash'. Also exported outside the database (see verify.py)."""

    __tablename__ = "daily_anchors"

    anchor_date: Mapped[date] = mapped_column(Date, primary_key=True)
    last_seq: Mapped[int] = mapped_column(BigInteger)
    root_hash: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
