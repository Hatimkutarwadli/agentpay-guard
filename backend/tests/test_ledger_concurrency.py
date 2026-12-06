"""Concurrency: the two properties that matter most for money.

1. 500 parallel requests with the same idempotency key → exactly 1 posting (SPEC Phase 1).
2. Many parallel holds against one wallet → it never goes negative.

All tasks are started at once with asyncio.gather. They share a pool of 50 DB
connections (Postgres allows 100 by default), so at any moment up to 50 transactions
are genuinely in flight and racing for the same key or the same balance.
"""

import asyncio

import pytest
from sqlalchemy import func, select

from app.ledger import service
from app.ledger.models import JournalEntry, Posting
from app.ledger.verify import verify_chain

pytestmark = pytest.mark.asyncio


async def test_500_parallel_duplicates_produce_exactly_one_entry(sessionmaker, user_id):
    # Create the accounts up front so every task races on the ledger write itself.
    async with sessionmaker() as s, s.begin():
        await service._user_accounts(s, user_id)

    async def attempt():
        async with sessionmaker() as s, s.begin():
            return await service.fund(
                s, user_id=user_id, amount_paise=12_000, idempotency_key="order-42"
            )

    results = await asyncio.gather(*(attempt() for _ in range(500)))

    async with sessionmaker() as s:
        n_entries = await s.scalar(select(func.count()).select_from(JournalEntry))
        n_postings = await s.scalar(select(func.count()).select_from(Posting))
        report = await verify_chain(s)

    assert n_entries == 1
    assert n_postings == 2  # one debit + one credit
    assert sum(not r.replayed for r in results) == 1  # exactly one call did the write
    assert len({r.entry_hash for r in results}) == 1  # everyone got the same answer
    assert report.ok


async def test_parallel_holds_never_overdraw_the_wallet(sessionmaker, user_id):
    async with sessionmaker() as s, s.begin():
        await service.fund(s, user_id=user_id, amount_paise=100_000, idempotency_key="fund")

    # 200 holds of ₹10 against a ₹1,000 wallet: exactly 100 can succeed.
    async def attempt(i):
        try:
            async with sessionmaker() as s, s.begin():
                await service.hold(
                    s, user_id=user_id, amount_paise=1_000, idempotency_key=f"hold-{i}"
                )
            return True
        except service.InsufficientFunds:
            return False

    outcomes = await asyncio.gather(*(attempt(i) for i in range(200)))

    async with sessionmaker() as s:
        wallet = await service.get_or_create_account(
            s, user_id, "wallet", service.AccountType.ASSET
        )
        balance = await service.account_balance(s, wallet)
        seqs = (await s.scalars(select(JournalEntry.seq).order_by(JournalEntry.seq))).all()
        report = await verify_chain(s)

    assert sum(outcomes) == 100
    assert balance == 0
    assert seqs == list(range(1, 102))  # 1 funding + 100 holds, no gaps
    assert report.ok
