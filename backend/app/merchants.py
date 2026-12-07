"""Merchants known to AgentPay Guard.

`category` and `verified` come from *our* database (seed data or an admin), never from
anything an agent says. That's what makes "food only" or "verified merchants only"
enforceable: an agent can't claim a merchant is a verified food shop.
"""

from datetime import datetime

from sqlalchemy import BigInteger, Boolean, DateTime, Identity, Text, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class Merchant(Base):
    __tablename__ = "merchants"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    name: Mapped[str] = mapped_column(Text)
    category: Mapped[str] = mapped_column(Text)
    verified: Mapped[bool] = mapped_column(Boolean)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


DEMO_MERCHANTS = [
    # name, category, verified
    ("SnackKart", "food", True),
    ("Chai Point", "food", True),
    ("Roadside Rolls", "food", False),  # real food shop, but not verified
    ("GadgetHub", "electronics", True),  # verified, but not food
]


async def seed_demo_merchants(session: AsyncSession) -> dict[str, int]:
    """Idempotent: creates the demo merchants if missing; returns name → id."""
    existing = {m.name: m for m in await session.scalars(select(Merchant))}
    for name, category, verified in DEMO_MERCHANTS:
        if name not in existing:
            m = Merchant(name=name, category=category, verified=verified)
            session.add(m)
            existing[name] = m
    await session.flush()
    return {name: m.id for name, m in existing.items()}
