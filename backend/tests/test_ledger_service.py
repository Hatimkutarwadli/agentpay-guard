"""Behaviour of the ledger service: money flows, idempotency, overdraft, reversal."""

import pytest

from app.ledger import service
from app.ledger.domain import Direction, EntryKind, InvalidEntry, PostingSpec
from app.ledger.verify import verify_chain
from tests.conftest import create_user

pytestmark = pytest.mark.asyncio


async def balances(sm, user_id):
    async with sm() as s:
        out = {}
        for code in (service.WALLET, service.WALLET_HELD, service.FUNDING):
            acc = await service.get_or_create_account(
                s,
                user_id,
                code,
                service.AccountType.EQUITY if code == "funding" else service.AccountType.ASSET,
            )
            out[code] = await service.account_balance(s, acc)
        await s.rollback()
        return out


async def test_fund_hold_settle_release_flow(sessionmaker, user_id):
    async with sessionmaker() as s, s.begin():
        await service.fund(s, user_id=user_id, amount_paise=50_000, idempotency_key="fund-1")
        await service.hold(s, user_id=user_id, amount_paise=12_000, idempotency_key="hold-1")
        await service.settle(
            s,
            user_id=user_id,
            agent_code="shopper",
            amount_paise=12_000,
            idempotency_key="settle-1",
        )
        await service.hold(s, user_id=user_id, amount_paise=22_000, idempotency_key="hold-2")
        await service.release(s, user_id=user_id, amount_paise=22_000, idempotency_key="rel-2")

    assert await balances(sessionmaker, user_id) == {
        "wallet": 38_000,  # ₹500 funded - ₹120 spent; the ₹220 hold was released
        "wallet_held": 0,
        "funding": 50_000,
    }
    async with sessionmaker() as s:
        spend = await service.get_or_create_account(
            s, user_id, "agent_spend:shopper", service.AccountType.EXPENSE
        )
        assert await service.account_balance(s, spend) == 12_000
        report = await verify_chain(s)
    assert report.ok and report.entries_checked == 5 and report.head_seq == 5


async def test_seq_is_gapless_and_chain_links(sessionmaker, user_id):
    async with sessionmaker() as s, s.begin():
        entries = [
            await service.fund(s, user_id=user_id, amount_paise=100, idempotency_key=f"k{i}")
            for i in range(5)
        ]
    assert [e.seq for e in entries] == [1, 2, 3, 4, 5]
    assert entries[0].prev_hash == "0" * 64
    for prev, nxt in zip(entries, entries[1:], strict=False):
        assert nxt.prev_hash == prev.entry_hash


async def test_retry_with_same_key_and_payload_returns_original(sessionmaker, user_id):
    async with sessionmaker() as s, s.begin():
        first = await service.fund(s, user_id=user_id, amount_paise=500, idempotency_key="dup")
    async with sessionmaker() as s, s.begin():
        again = await service.fund(s, user_id=user_id, amount_paise=500, idempotency_key="dup")

    assert again.replayed and not first.replayed
    assert (again.id, again.seq, again.entry_hash) == (first.id, first.seq, first.entry_hash)
    assert (await balances(sessionmaker, user_id))["wallet"] == 500  # posted once, not twice


async def test_same_key_different_payload_is_a_conflict(sessionmaker, user_id):
    async with sessionmaker() as s, s.begin():
        await service.fund(s, user_id=user_id, amount_paise=500, idempotency_key="dup")
    with pytest.raises(service.IdempotencyConflict):
        async with sessionmaker() as s, s.begin():
            await service.fund(s, user_id=user_id, amount_paise=501, idempotency_key="dup")


async def test_hold_cannot_overdraw_wallet(sessionmaker, user_id):
    async with sessionmaker() as s, s.begin():
        await service.fund(s, user_id=user_id, amount_paise=10_000, idempotency_key="f")
    with pytest.raises(service.InsufficientFunds):
        async with sessionmaker() as s, s.begin():
            await service.hold(s, user_id=user_id, amount_paise=10_001, idempotency_key="h")
    # Exactly the full balance is fine.
    async with sessionmaker() as s, s.begin():
        await service.hold(s, user_id=user_id, amount_paise=10_000, idempotency_key="h2")
    assert (await balances(sessionmaker, user_id))["wallet"] == 0


async def test_cannot_settle_or_release_more_than_is_held(sessionmaker, user_id):
    async with sessionmaker() as s, s.begin():
        await service.fund(s, user_id=user_id, amount_paise=10_000, idempotency_key="f")
        await service.hold(s, user_id=user_id, amount_paise=3_000, idempotency_key="h")
    with pytest.raises(service.InsufficientFunds):
        async with sessionmaker() as s, s.begin():
            await service.release(s, user_id=user_id, amount_paise=3_001, idempotency_key="r")
    with pytest.raises(service.InsufficientFunds):
        async with sessionmaker() as s, s.begin():
            await service.settle(
                s, user_id=user_id, agent_code="a", amount_paise=3_001, idempotency_key="s"
            )


async def test_failed_transaction_leaves_no_trace(sessionmaker, user_id):
    """If the caller's transaction rolls back, nothing was posted and no seq was used."""
    async with sessionmaker() as s, s.begin():
        await service.fund(s, user_id=user_id, amount_paise=100, idempotency_key="a")
    with pytest.raises(RuntimeError):
        async with sessionmaker() as s, s.begin():
            await service.fund(s, user_id=user_id, amount_paise=100, idempotency_key="b")
            raise RuntimeError("caller failed after posting")
    async with sessionmaker() as s, s.begin():
        nxt = await service.fund(s, user_id=user_id, amount_paise=100, idempotency_key="c")
    assert nxt.seq == 2  # no gap left by the rolled-back entry


async def test_reversal_nets_to_zero_and_only_once(sessionmaker, user_id):
    async with sessionmaker() as s, s.begin():
        wrong = await service.fund(s, user_id=user_id, amount_paise=7_700, idempotency_key="oops")
        rev = await service.reverse(s, entry_id=wrong.id, idempotency_key="fix-oops")
    assert rev.kind is EntryKind.REVERSAL and rev.reverses_entry_id == wrong.id
    assert {(p.account_id, p.direction) for p in rev.postings} == {
        (p.account_id, Direction.CREDIT if p.direction is Direction.DEBIT else Direction.DEBIT)
        for p in wrong.postings
    }
    assert await balances(sessionmaker, user_id) == {"wallet": 0, "wallet_held": 0, "funding": 0}

    # Retrying the same reversal request is fine (idempotent)...
    async with sessionmaker() as s, s.begin():
        again = await service.reverse(s, entry_id=wrong.id, idempotency_key="fix-oops")
    assert again.replayed and again.id == rev.id
    # ...but a second, different reversal of the same entry is refused.
    with pytest.raises(service.AlreadyReversed):
        async with sessionmaker() as s, s.begin():
            await service.reverse(s, entry_id=wrong.id, idempotency_key="fix-oops-again")
    # And a reversal can't itself be reversed.
    with pytest.raises(InvalidEntry, match="cannot itself be reversed"):
        async with sessionmaker() as s, s.begin():
            await service.reverse(s, entry_id=rev.id, idempotency_key="undo-fix")


async def test_reversal_cannot_unhold_money_already_spent(sessionmaker, user_id):
    async with sessionmaker() as s, s.begin():
        await service.fund(s, user_id=user_id, amount_paise=5_000, idempotency_key="f")
        h = await service.hold(s, user_id=user_id, amount_paise=5_000, idempotency_key="h")
        st = await service.settle(
            s, user_id=user_id, agent_code="a", amount_paise=5_000, idempotency_key="s"
        )
    # Reversing the hold first would make wallet_held negative: refused.
    with pytest.raises(service.InsufficientFunds):
        async with sessionmaker() as s, s.begin():
            await service.reverse(s, entry_id=h.id, idempotency_key="rev-h")
    # Reverse in the right order (settle, then hold) and the money is back in the wallet.
    async with sessionmaker() as s, s.begin():
        await service.reverse(s, entry_id=st.id, idempotency_key="rev-s")
        await service.reverse(s, entry_id=h.id, idempotency_key="rev-h2")
    assert (await balances(sessionmaker, user_id))["wallet"] == 5_000


async def test_entry_cannot_mix_users(sessionmaker, user_id):
    other = await create_user(sessionmaker, "someone-else")
    async with sessionmaker() as s, s.begin():
        mine = await service.get_or_create_account(s, user_id, "wallet", service.AccountType.ASSET)
        theirs = await service.get_or_create_account(s, other, "wallet", service.AccountType.ASSET)
    with pytest.raises(InvalidEntry, match="same user"):
        async with sessionmaker() as s, s.begin():
            await service.post_entry(
                s,
                idempotency_key="steal",
                kind=EntryKind.FUNDING,
                postings=[
                    PostingSpec(mine, Direction.DEBIT, 100),
                    PostingSpec(theirs, Direction.CREDIT, 100),
                ],
            )


async def test_float_amount_never_reaches_the_database(sessionmaker, user_id):
    with pytest.raises(InvalidEntry, match="integer number of paise"):
        async with sessionmaker() as s, s.begin():
            await service.fund(s, user_id=user_id, amount_paise=120.0, idempotency_key="f")
