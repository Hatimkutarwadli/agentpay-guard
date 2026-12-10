from datetime import datetime

from sqlalchemy import BigInteger, DateTime, Float, ForeignKey, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class AutoApproveSetting(Base):
    """The owner's opt-in, per agent. No row means off."""

    __tablename__ = "auto_approve_settings"

    agent_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("agents.id"), primary_key=True)
    mode: Mapped[str] = mapped_column(Text)  # off | shadow | auto
    threshold: Mapped[float] = mapped_column(Float)
    cap_paise: Mapped[int] = mapped_column(BigInteger)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
