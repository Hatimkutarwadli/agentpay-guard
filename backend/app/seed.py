"""Demo data for local development: one user, the demo merchants, and ₹1,000 in the wallet.

uv run python -m app.seed             (or: make seed)
uv run python -m app.seed --top-up    (or: make top-up)  dev only: add another ₹1,000

Safe to run repeatedly: the user is found by name, merchants are created only if missing, and the
funding entry uses a fixed idempotency key, so the wallet is funded exactly once. A top-up is a
separate, deliberate action: each one is a new funding entry with the next numbered key.
"""

import asyncio
import sys

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.db import make_engine, make_sessionmaker
from app.ledger import service as ledger
from app.ledger.models import JournalEntry, User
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


async def top_up(session: AsyncSession, user_id: int) -> int:
    """Add DEMO_FUNDING_PAISE to the wallet (dev demos drain it). Returns the new balance.

    Key `seed:topup:user:{id}:{n}`, n = number of earlier top-ups + 1: a retry of the SAME run
    can't double-fund, and each new run is a new, visible funding entry in the ledger. Two runs
    at the same moment pick the same n, so only ONE is funded (the safe direction: never
    twice). Dev only: `_main` refuses --top-up unless APP_ENV=dev.
    """
    prefix = f"seed:topup:user:{user_id}:"
    done = await session.scalar(
        select(func.count()).where(JournalEntry.idempotency_key.startswith(prefix))
    )
    await ledger.fund(
        session,
        user_id=user_id,
        amount_paise=DEMO_FUNDING_PAISE,
        idempotency_key=f"{prefix}{done + 1}",
    )
    wallet_id = await ledger.get_or_create_account(
        session, user_id, ledger.WALLET, ledger.AccountType.ASSET
    )
    return await ledger.account_balance(session, wallet_id)


async def _main(topup: bool) -> None:
    settings = Settings()
    if topup and settings.app_env != "dev":
        raise SystemExit("--top-up is only for APP_ENV=dev")
    engine = make_engine(settings.database_url)
    try:
        async with make_sessionmaker(engine)() as s, s.begin():
            user_id, merchants, wallet = await seed(s)
            if topup:
                wallet = await top_up(s, user_id)
    finally:
        await engine.dispose()
    print(f"user_id={user_id}  wallet=Rs {wallet / 100:,.2f}")
    for name, mid in merchants.items():
        print(f"  merchant {mid}: {name}")


if __name__ == "__main__":
    asyncio.run(_main("--top-up" in sys.argv[1:]))
