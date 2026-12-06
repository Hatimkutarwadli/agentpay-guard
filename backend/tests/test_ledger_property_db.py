"""Property test against real Postgres: random transactions keep the books balanced.

Hypothesis generates random sequences of operations (fund / hold / settle / release /
reverse, with random amounts, plus some invalid entries that must be rejected). After
each sequence we check, *in the database*:

* the trial balance is zero: total debits == total credits across all postings
* every account's balance equals the sum a simple Python model predicts
* no protected account is negative
* the hash chain verifies

Fewer examples than the in-memory test (each one hits a real database), but this is what
proves the SQL, the triggers and the service agree with the rules.
"""

import asyncio

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from sqlalchemy import func, select

from app.db import make_engine, make_sessionmaker
from app.ledger import service
from app.ledger.domain import Direction, EntryKind, InvalidEntry, PostingSpec
from app.ledger.models import Account, JournalEntry, Posting
from app.ledger.verify import verify_chain
from tests.conftest import TEST_DATABASE_URL, create_user, reset_ledger

amount = st.integers(min_value=1, max_value=50_000_000)  # up to ₹5 lakh
op = st.one_of(
    st.tuples(st.just("fund"), amount),
    st.tuples(st.just("hold"), amount),
    st.tuples(st.just("settle"), amount),
    st.tuples(st.just("release"), amount),
    st.tuples(st.just("reverse"), st.integers(min_value=0, max_value=50)),
    st.tuples(st.just("unbalanced"), amount),
)


async def run_ops(ops):
    engine = make_engine(TEST_DATABASE_URL)
    try:
        await reset_ledger(engine)
        sm = make_sessionmaker(engine)
        user = await create_user(sm)
        model = {"wallet": 0, "wallet_held": 0, "funding": 0, "agent_spend:bot": 0}
        posted = []  # (entry_id, kind, amount) of non-reversal entries not yet reversed

        for i, (name, value) in enumerate(ops):
            key = f"op-{i}"
            try:
                async with sm() as s, s.begin():
                    if name == "fund":
                        e = await service.fund(
                            s, user_id=user, amount_paise=value, idempotency_key=key
                        )
                    elif name == "hold":
                        e = await service.hold(
                            s, user_id=user, amount_paise=value, idempotency_key=key
                        )
                    elif name == "settle":
                        e = await service.settle(
                            s,
                            user_id=user,
                            agent_code="bot",
                            amount_paise=value,
                            idempotency_key=key,
                        )
                    elif name == "release":
                        e = await service.release(
                            s, user_id=user, amount_paise=value, idempotency_key=key
                        )
                    elif name == "reverse":
                        if not posted:
                            continue
                        idx = value % len(posted)
                        target_id, target_kind, target_amount = posted[idx]
                        e = await service.reverse(s, entry_id=target_id, idempotency_key=key)
                        posted.pop(idx)  # only once the reversal succeeded
                    else:  # unbalanced: must be rejected, must leave no trace
                        wallet, _, funding = await service._user_accounts(s, user)
                        await service.post_entry(
                            s,
                            idempotency_key=key,
                            kind=EntryKind.FUNDING,
                            postings=[
                                PostingSpec(wallet, Direction.DEBIT, value + 1),
                                PostingSpec(funding, Direction.CREDIT, value),
                            ],
                        )
                        raise AssertionError("unbalanced entry was accepted")
            except (service.InsufficientFunds, InvalidEntry):
                continue

            # Update the simple Python model of what the balances should be.
            moves = {
                "fund": ("wallet", "funding"),  # (account that goes up, account that goes...)
                "hold": ("wallet_held", "wallet"),
                "settle": ("agent_spend:bot", "wallet_held"),
                "release": ("wallet", "wallet_held"),
            }
            if name == "reverse":
                up, down = moves[target_kind]
                sign, amt = -1, target_amount
            else:
                up, down = moves[name]
                sign, amt = 1, value
                posted.append((e.id, name, value))
            model[up] += sign * amt
            # funding is credit-normal: a fund raises it, the other moves lower `down`
            model[down] += sign * amt if down == "funding" else -sign * amt

        async with sm() as s:
            debits = await s.scalar(
                select(func.coalesce(func.sum(Posting.amount_paise), 0)).where(
                    Posting.direction == "debit"
                )
            )
            credits = await s.scalar(
                select(func.coalesce(func.sum(Posting.amount_paise), 0)).where(
                    Posting.direction == "credit"
                )
            )
            assert debits == credits, "trial balance is not zero"

            accounts = (await s.scalars(select(Account).where(Account.user_id == user))).all()
            actual = {a.code: await service.account_balance(s, a.id) for a in accounts}
            for code, expected in model.items():
                assert actual.get(code, 0) == expected, (code, actual, model)
            assert actual.get("wallet", 0) >= 0 and actual.get("wallet_held", 0) >= 0

            report = await verify_chain(s)
            assert report.ok, report
            n = await s.scalar(select(func.count()).select_from(JournalEntry))
            assert report.entries_checked == n
    finally:
        await engine.dispose()


@settings(max_examples=25, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(st.lists(op, min_size=1, max_size=25))
def test_random_transactions_keep_books_balanced(migrated_db, ops):
    # Synchronous test + asyncio.run per example: Hypothesis drives the examples, and each
    # one gets a fresh event loop and connection pool.
    asyncio.run(run_ops(ops))
