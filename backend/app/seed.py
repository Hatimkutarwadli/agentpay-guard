"""Demo data for local development: one user, the demo merchants, and ₹1,000 in the wallet.

uv run python -m app.seed      (or: make seed)

Safe to run repeatedly: the user is found by name, merchants are created only if missing, and the
funding entry uses a fixed idempotency key, so the wallet is funded exactly once.
"""

import asyncio

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.db import make_engine, make_sessionmaker
from app.ledger import service as ledger
from app.ledger.models import User
from app.merchants import seed_demo_merchants

DEMO_USER = "demo"
DEMO_FUNDING_PAISE = 100_000  # ₹1,000


async def seed(session: AsyncSession) -> tuple[int, dict[str, int], int]:
    """Returns (user_id, merchant name → id, wallet balance in paise)."""
    user = await session.scalar(select(User).where(User.name == DEMO_USER).order_by(User.id))
    if user is None:
        user = User(name=DEMO_USER)
        session.add(user)
        await session.flush()
    merchants = await seed_demo_merchants(session)
    await ledger.fund(
        session,
        user_id=user.id,
        amount_paise=DEMO_FUNDING_PAISE,
        idempotency_key=f"seed:fund:user:{user.id}",
    )
    wallet_id = await ledger.get_or_create_account(
        session, user.id, ledger.WALLET, ledger.AccountType.ASSET
    )
    wallet = await ledger.account_balance(session, wallet_id)
    return user.id, merchants, wallet


async def _main() -> None:
    engine = make_engine(Settings().database_url)
    try:
        async with make_sessionmaker(engine)() as s, s.begin():
            user_id, merchants, wallet = await seed(s)
    finally:
        await engine.dispose()
    print(f"user_id={user_id}  wallet=Rs {wallet / 100:,.2f}")
    for name, mid in merchants.items():
        print(f"  merchant {mid}: {name}")


if __name__ == "__main__":
    asyncio.run(_main())
