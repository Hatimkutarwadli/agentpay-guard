"""The database itself enforces the ledger rules, even if Python code is bypassed.

These tests talk to Postgres with raw SQL, skipping the service layer on purpose:
they prove a buggy caller or a hand-typed query still can't break the books.
"""

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError

from app.ledger import service

pytestmark = pytest.mark.asyncio


async def _posted_entry(sessionmaker, user_id):
    async with sessionmaker() as s, s.begin():
        return await service.fund(s, user_id=user_id, amount_paise=50_000, idempotency_key="f1")


async def _raw_entry(conn, seq: int, key: str) -> int:
    return await conn.scalar(
        text(
            """
            INSERT INTO journal_entries
                (seq, idempotency_key, request_hash, kind, created_at, prev_hash, entry_hash)
            VALUES (:seq, :key, repeat('a', 64), 'funding', now(), repeat('0', 64),
                    md5(:key) || md5(:key))
            RETURNING id
            """
        ),
        {"seq": seq, "key": key},
    )


async def _account_ids(conn, user_id):
    rows = await conn.execute(
        text("SELECT code, id FROM accounts WHERE user_id = :u"), {"u": user_id}
    )
    return dict(rows.all())


async def test_unbalanced_entry_is_rejected_at_commit(db_engine, sessionmaker, user_id):
    await _posted_entry(sessionmaker, user_id)  # creates the accounts
    with pytest.raises(DBAPIError, match="unbalanced"):
        async with db_engine.begin() as conn:
            acc = await _account_ids(conn, user_id)
            entry_id = await _raw_entry(conn, 2, "raw-unbalanced")
            await conn.execute(
                text(
                    """
                    INSERT INTO postings (journal_entry_id, account_id, amount_paise, direction)
                    VALUES (:e, :w, 100, 'debit'), (:e, :f, 99, 'credit')
                    """
                ),
                {"e": entry_id, "w": acc["wallet"], "f": acc["funding"]},
            )
            # No error yet: the check is DEFERRED and runs at COMMIT (end of this block).


async def test_entry_with_one_posting_is_rejected(db_engine, sessionmaker, user_id):
    await _posted_entry(sessionmaker, user_id)
    with pytest.raises(DBAPIError, match="at least 2"):
        async with db_engine.begin() as conn:
            acc = await _account_ids(conn, user_id)
            entry_id = await _raw_entry(conn, 2, "raw-single")
            await conn.execute(
                text(
                    "INSERT INTO postings (journal_entry_id, account_id, amount_paise, direction)"
                    " VALUES (:e, :w, 100, 'debit')"
                ),
                {"e": entry_id, "w": acc["wallet"]},
            )


async def test_entry_without_postings_is_rejected(db_engine):
    with pytest.raises(DBAPIError, match="at least 2"):
        async with db_engine.begin() as conn:
            await _raw_entry(conn, 1, "raw-empty")


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE postings SET amount_paise = 1",
        "DELETE FROM postings",
        "TRUNCATE postings CASCADE",
        "UPDATE journal_entries SET kind = 'hold'",
        "DELETE FROM journal_entries",
        "TRUNCATE journal_entries CASCADE",
        "UPDATE accounts SET code = 'renamed'",
        "DELETE FROM accounts",
    ],
)
async def test_ledger_tables_are_append_only(db_engine, sessionmaker, user_id, sql):
    await _posted_entry(sessionmaker, user_id)
    with pytest.raises(DBAPIError, match="append-only"):
        async with db_engine.begin() as conn:
            await conn.execute(text(sql))


async def test_negative_and_zero_amounts_are_rejected_by_check_constraint(
    db_engine, sessionmaker, user_id
):
    await _posted_entry(sessionmaker, user_id)
    for amount in (0, -100):
        with pytest.raises(IntegrityError, match="ck_postings_amount_positive"):
            async with db_engine.begin() as conn:
                acc = await _account_ids(conn, user_id)
                entry_id = await _raw_entry(conn, 2, f"raw-{amount}")
                await conn.execute(
                    text(
                        "INSERT INTO postings"
                        " (journal_entry_id, account_id, amount_paise, direction)"
                        " VALUES (:e, :w, :a, 'debit'), (:e, :f, :a, 'credit')"
                    ),
                    {"e": entry_id, "w": acc["wallet"], "f": acc["funding"], "a": amount},
                )
