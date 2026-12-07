"""Tampering: simulate an attacker with database-admin rights.

The append-only triggers stop accidents and normal users. An attacker who is a DB superuser
can switch them off, which these tests simulate with `session_replication_role = replica`.
The point: even then, the tampering is *detected*.

* edit an old row             → verify_chain() names the first bad seq
* delete a row from the middle → verify_chain() reports the gap
* rewrite history and recompute every hash so verify_chain() passes
                               → the anchor published outside the DB exposes it
"""

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select, text

from app.ledger import service
from app.ledger.domain import Direction, EntryKind, PostingSpec, compute_entry_hash
from app.ledger.models import JournalEntry, Posting
from app.ledger.verify import (
    create_anchor,
    load_exported_anchors,
    verify_against_anchors,
    verify_chain,
)
from tests.conftest import bypass_triggers

pytestmark = pytest.mark.asyncio

TZ = "Asia/Kolkata"


async def build_chain(sm, user_id, n=10):
    async with sm() as s, s.begin():
        await service.fund(s, user_id=user_id, amount_paise=1_000_000, idempotency_key="fund")
        for i in range(2, n + 1):
            await service.hold(s, user_id=user_id, amount_paise=100 * i, idempotency_key=f"h{i}")


async def as_attacker(engine, sql, **params):
    async with engine.begin() as conn:
        await bypass_triggers(conn)
        await conn.execute(text(sql), params)


async def report(sm):
    async with sm() as s:
        return await verify_chain(s)


async def test_untampered_chain_verifies(sessionmaker, user_id):
    await build_chain(sessionmaker, user_id)
    r = await report(sessionmaker)
    assert r.ok and r.entries_checked == 10 and r.first_bad_seq is None


async def test_append_only_trigger_blocks_normal_edits(db_engine, sessionmaker, user_id):
    await build_chain(sessionmaker, user_id)
    with pytest.raises(Exception, match="append-only"):
        async with db_engine.begin() as conn:  # no trigger bypass
            await conn.execute(text("UPDATE postings SET amount_paise = 1"))


async def test_editing_an_old_posting_amount_is_detected(db_engine, sessionmaker, user_id):
    await build_chain(sessionmaker, user_id)
    # Change both sides of entry #4 so it still balances: only the hash can catch this.
    await as_attacker(
        db_engine,
        "UPDATE postings SET amount_paise = 1 "
        "WHERE journal_entry_id = (SELECT id FROM journal_entries WHERE seq = 4)",
    )
    r = await report(sessionmaker)
    assert not r.ok
    assert r.first_bad_seq == 4
    assert "entry_hash mismatch" in r.reason


async def test_unbalancing_an_old_entry_is_detected(db_engine, sessionmaker, user_id):
    await build_chain(sessionmaker, user_id)
    await as_attacker(
        db_engine,
        "UPDATE postings SET amount_paise = amount_paise + 1 WHERE id = ("
        " SELECT min(p.id) FROM postings p JOIN journal_entries e ON e.id = p.journal_entry_id"
        " WHERE e.seq = 6)",
    )
    r = await report(sessionmaker)
    assert (r.ok, r.first_bad_seq) == (False, 6)
    assert "unbalanced" in r.reason


@pytest.mark.parametrize(
    "column_sql",
    [
        "kind = 'settle'",
        "idempotency_key = 'forged'",
        "created_at = created_at - interval '1 day'",
        "prev_hash = repeat('0', 64)",
    ],
)
async def test_editing_any_entry_column_is_detected(db_engine, sessionmaker, user_id, column_sql):
    await build_chain(sessionmaker, user_id)
    await as_attacker(db_engine, f"UPDATE journal_entries SET {column_sql} WHERE seq = 7")
    r = await report(sessionmaker)
    assert (r.ok, r.first_bad_seq) == (False, 7)


async def test_moving_a_posting_to_another_account_is_detected(db_engine, sessionmaker, user_id):
    await build_chain(sessionmaker, user_id)
    async with sessionmaker() as s, s.begin():
        other = await service.get_or_create_account(
            s, user_id, "attacker", service.AccountType.ASSET
        )
    await as_attacker(
        db_engine,
        "UPDATE postings SET account_id = :acc WHERE id = ("
        " SELECT min(p.id) FROM postings p JOIN journal_entries e ON e.id = p.journal_entry_id"
        " WHERE e.seq = 3)",
        acc=other,
    )
    r = await report(sessionmaker)
    assert (r.ok, r.first_bad_seq) == (False, 3)


async def test_deleting_a_middle_entry_is_detected(db_engine, sessionmaker, user_id):
    await build_chain(sessionmaker, user_id)
    await as_attacker(
        db_engine,
        "DELETE FROM postings WHERE journal_entry_id = (SELECT id FROM journal_entries"
        " WHERE seq = 5)",
    )
    await as_attacker(db_engine, "DELETE FROM journal_entries WHERE seq = 5")
    r = await report(sessionmaker)
    assert (r.ok, r.first_bad_seq) == (False, 5)
    assert "missing" in r.reason


async def _rewrite_history(engine, sm, from_seq: int) -> None:
    """The strongest attack: change an amount, then recompute every hash after it,
    so the chain is internally consistent again."""
    await as_attacker(
        engine,
        "UPDATE postings SET amount_paise = 1 "
        "WHERE journal_entry_id = (SELECT id FROM journal_entries WHERE seq = :s)",
        s=from_seq,
    )
    async with sm() as s:
        entries = (await s.scalars(select(JournalEntry).order_by(JournalEntry.seq))).all()
        postings = (await s.scalars(select(Posting))).all()
    by_entry: dict[int, list[PostingSpec]] = {}
    for p in postings:
        by_entry.setdefault(p.journal_entry_id, []).append(
            PostingSpec(p.account_id, Direction(p.direction), p.amount_paise)
        )
    prev = None
    for e in entries:
        if e.seq < from_seq:
            prev = e.entry_hash
            continue
        new_hash = compute_entry_hash(
            prev_hash=prev,
            seq=e.seq,
            kind=EntryKind(e.kind),
            idempotency_key=e.idempotency_key,
            created_at=e.created_at,
            reverses_entry_id=e.reverses_entry_id,
            postings=by_entry[e.id],
            payment_request_id=e.payment_request_id,
        )
        await as_attacker(
            engine,
            "UPDATE journal_entries SET prev_hash = :p, entry_hash = :h WHERE id = :id",
            p=prev,
            h=new_hash,
            id=e.id,
        )
        prev = new_hash


def _today() -> datetime:
    return datetime.now(ZoneInfo(TZ)).date()


async def test_full_rewrite_passes_chain_check_but_fails_anchor_check(
    db_engine, sessionmaker, user_id, tmp_path
):
    await build_chain(sessionmaker, user_id)
    async with sessionmaker() as s, s.begin():
        anchor = await create_anchor(s, _today(), tz=TZ, export_dir=tmp_path)
    assert anchor is not None and anchor.last_seq == 10

    await _rewrite_history(db_engine, sessionmaker, from_seq=4)

    # The chain alone is fooled: every hash is consistent again.
    assert (await report(sessionmaker)).ok

    # The anchor exported outside the DB is not fooled.
    published = load_exported_anchors(tmp_path)
    async with sessionmaker() as s:
        result = await verify_against_anchors(s, published)
    assert not result.ok
    assert result.failed_date == _today().isoformat()
    assert "rewritten" in result.reason


async def test_deleting_the_newest_entries_is_caught_by_anchor(
    db_engine, sessionmaker, user_id, tmp_path
):
    await build_chain(sessionmaker, user_id)
    async with sessionmaker() as s, s.begin():
        await create_anchor(s, _today(), tz=TZ, export_dir=tmp_path)

    # Chop off the last two entries: the remaining chain is still perfectly linked.
    for seq in (10, 9):
        await as_attacker(
            db_engine,
            "DELETE FROM postings WHERE journal_entry_id ="
            " (SELECT id FROM journal_entries WHERE seq = :s)",
            s=seq,
        )
        await as_attacker(db_engine, "DELETE FROM journal_entries WHERE seq = :s", s=seq)

    assert (await report(sessionmaker)).ok  # chain can't tell
    async with sessionmaker() as s:
        result = await verify_against_anchors(s, load_exported_anchors(tmp_path))
    assert not result.ok and "no longer exists" in result.reason


async def test_anchor_is_idempotent_and_export_never_overwrites(sessionmaker, user_id, tmp_path):
    await build_chain(sessionmaker, user_id, n=3)
    async with sessionmaker() as s, s.begin():
        first = await create_anchor(s, _today(), tz=TZ, export_dir=tmp_path)
    async with sessionmaker() as s, s.begin():
        await service.fund(s, user_id=user_id, amount_paise=1, idempotency_key="later")
        second = await create_anchor(s, _today(), tz=TZ, export_dir=tmp_path)
    assert second == first  # same day → same anchor, even though the chain grew
    assert load_exported_anchors(tmp_path) == [first]
    async with sessionmaker() as s:
        assert (await verify_against_anchors(s, [first])).ok


async def test_no_anchor_for_a_day_with_no_entries(sessionmaker, tmp_path):
    async with sessionmaker() as s, s.begin():
        assert await create_anchor(s, _today(), tz=TZ, export_dir=tmp_path) is None
