from datetime import datetime

from sqlalchemy import BigInteger, DateTime, ForeignKey, Identity, Integer, Text, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class PolicyRecord(Base):
    """A versioned policy for one agent: draft → active → archived.

    A draft does nothing until the user confirms it. At most one policy per agent is
    active (a partial unique index enforces this in the database).
    """

    __tablename__ = "policies"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"))
    agent_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("agents.id"), index=True)
    version: Mapped[int] = mapped_column(Integer)
    source_text: Mapped[str] = mapped_column(Text)  # the English mandate (Phase 5)
    compiled_json: Mapped[dict] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(Text)  # draft | active | archived
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
