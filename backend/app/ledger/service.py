"""The ledger's only write path.

`post_entry` runs inside the *caller's* transaction and does not commit. A later phase
can then do "hold money + update payment state" atomically in one transaction. The
advisory lock it takes is held until that transaction commits or rolls back.

Write path (all inside one transaction):
    1. validate (pure, domain.py)
    2. take the ledger lock: one writer at a time, so seq is gapless and the chain linear
    3. idempotency: key seen before? same payload → return original; different → conflict
    4. overdraft: accounts that must not go negative are checked *under the lock*
    5. read chain head (seq, entry_hash), insert seq + 1 with prev_hash and entry_hash

Isolation: the default READ COMMITTED is what we want here. Each statement after the
lock takes a fresh snapshot, so it sees everything committed by the previous lock holder.
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import case, func, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.ledger.domain import (
    GENESIS_HASH,
    AccountType,
    Direction,
    EntryKind,
    InvalidEntry,
    PostingSpec,
    compute_entry_hash,
    compute_request_hash,
    normal_balance,
    signed_amount,
    validate_idempotency_key,
    validate_postings,
)
from app.ledger.models import Account, JournalEntry, Posting

# Arbitrary constant naming "the ledger" for pg_advisory_xact_lock. ASCII "LEDG".
LEDGER_LOCK_KEY = 0x4C454447

# Standard per-user account codes.
WALLET = "wallet"  # asset: spendable money
WALLET_HELD = "wallet_held"  # asset: money reserved for in-flight payments
FUNDING = "funding"  # equity: where demo top-ups come from


class LedgerError(Exception):
    """Base class for ledger rule violations raised by the service."""


class IdempotencyConflict(LedgerError):
    """The idempotency key was already used for a *different* request (→ HTTP 409)."""


class InsufficientFunds(LedgerError):
    """The entry would push a protected account below zero."""


class AlreadyReversed(LedgerError):
    """The entry has already been reversed (an entry can be reversed only once)."""


class EntryNotFound(LedgerError):
    pass


@dataclass(frozen=True)
class PostedEntry:
    id: int
    seq: int
    kind: EntryKind
    idempotency_key: str
    created_at: datetime
    prev_hash: str
    entry_hash: str
    reverses_entry_id: int | None
    payment_request_id: int | None
    postings: tuple[PostingSpec, ...]
    replayed: bool  # True when this call was an idempotent retry of an earlier one


def _spec(p: Posting) -> PostingSpec:
    return PostingSpec(p.account_id, Direction(p.direction), p.amount_paise)


async def _load_entry(session: AsyncSession, entry: JournalEntry, replayed: bool) -> PostedEntry:
    rows = await session.scalars(
        select(Posting).where(Posting.journal_entry_id == entry.id).order_by(Posting.id)
    )
    return PostedEntry(
        id=entry.id,
        seq=entry.seq,
        kind=EntryKind(entry.kind),
        idempotency_key=entry.idempotency_key,
        created_at=entry.created_at,
        prev_hash=entry.prev_hash,
        entry_hash=entry.entry_hash,
        reverses_entry_id=entry.reverses_entry_id,
        payment_request_id=entry.payment_request_id,
        postings=tuple(sorted(_spec(p) for p in rows)),
        replayed=replayed,
    )


async def account_balance(session: AsyncSession, account_id: int) -> int:
    """Balance in paise, from the account's point of view (see domain.normal_balance)."""
    account = await session.get(Account, account_id)
    if account is None:
        raise LedgerError(f"account {account_id} does not exist")
    debit_minus_credit = await session.scalar(
        select(
            func.coalesce(
                func.sum(
                    case(
                        (Posting.direction == "debit", Posting.amount_paise),
                        else_=-Posting.amount_paise,
                    )
                ),
                0,
            )
        ).where(Posting.account_id == account_id)
    )
    return normal_balance(AccountType(account.type), int(debit_minus_credit))


async def _check_accounts(session: AsyncSession, postings: Sequence[PostingSpec]) -> None:
    """All accounts must exist and belong to the same user: an entry never mixes users."""
    ids = {p.account_id for p in postings}
    rows = await session.execute(select(Account.id, Account.user_id).where(Account.id.in_(ids)))
    found = {row.id: row.user_id for row in rows}
    missing = ids - found.keys()
    if missing:
        raise InvalidEntry(f"unknown account id(s): {sorted(missing)}")
    if len(set(found.values())) != 1:
        raise InvalidEntry("all postings in an entry must belong to the same user")


async def _check_overdraft(
    session: AsyncSession, postings: Sequence[PostingSpec], non_negative: Iterable[int]
) -> None:
    for account_id in set(non_negative):
        account = await session.get(Account, account_id)
        if account is None:
            raise InvalidEntry(f"unknown account id: {account_id}")
        delta = normal_balance(
            AccountType(account.type),
            sum(
                signed_amount(p.direction, p.amount_paise)
                for p in postings
                if p.account_id == account_id
            ),
        )
        if delta >= 0:
            continue
        current = await account_balance(session, account_id)
        if current + delta < 0:
            raise InsufficientFunds(
                f"account {account.code!r} has {current} paise; this entry needs {-delta}"
            )


async def post_entry(
    session: AsyncSession,
    *,
    idempotency_key: str,
    kind: EntryKind,
    postings: Sequence[PostingSpec],
    reverses_entry_id: int | None = None,
    payment_request_id: int | None = None,
    non_negative: Iterable[int] = (),
) -> PostedEntry:
    """Append one balanced journal entry to the chain. Does not commit."""
    # 1. Pure validation: fail fast before touching the database or taking the lock.
    key = validate_idempotency_key(idempotency_key)
    canonical = validate_postings(postings)
    request_hash = compute_request_hash(kind, canonical, reverses_entry_id, payment_request_id)

    # 2. One writer at a time. Released automatically at COMMIT / ROLLBACK.
    await session.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": LEDGER_LOCK_KEY})

    # 3. Idempotency. Because we hold the lock, a concurrent duplicate has either fully
    #    committed (and we see it here) or hasn't started its insert yet.
    existing = await session.scalar(select(JournalEntry).where(JournalEntry.idempotency_key == key))
    if existing is not None:
        if existing.request_hash != request_hash:
            raise IdempotencyConflict(
                f"idempotency key {key!r} was already used for a different request"
            )
        return await _load_entry(session, existing, replayed=True)

    # 4. Business checks that depend on current state, also under the lock.
    if reverses_entry_id is not None:
        already = await session.scalar(
            select(JournalEntry.seq).where(JournalEntry.reverses_entry_id == reverses_entry_id)
        )
        if already is not None:
            raise AlreadyReversed(
                f"journal entry {reverses_entry_id} was already reversed by #{already}"
            )
    await _check_accounts(session, canonical)
    await _check_overdraft(session, canonical, non_negative)

    # 5. Extend the chain.
    head = (
        await session.execute(
            select(JournalEntry.seq, JournalEntry.entry_hash)
            .order_by(JournalEntry.seq.desc())
            .limit(1)
        )
    ).first()
    seq, prev_hash = (head.seq + 1, head.entry_hash) if head else (1, GENESIS_HASH)
    created_at = datetime.now(UTC)
    entry_hash = compute_entry_hash(
        prev_hash=prev_hash,
        seq=seq,
        kind=kind,
        idempotency_key=key,
        created_at=created_at,
        reverses_entry_id=reverses_entry_id,
        postings=canonical,
        payment_request_id=payment_request_id,
    )

    entry = JournalEntry(
        seq=seq,
        idempotency_key=key,
        request_hash=request_hash,
        kind=kind.value,
        reverses_entry_id=reverses_entry_id,
        payment_request_id=payment_request_id,
        created_at=created_at,
        prev_hash=prev_hash,
        entry_hash=entry_hash,
    )
    session.add(entry)
    await session.flush()  # assigns entry.id
    session.add_all(
        Posting(
            journal_entry_id=entry.id,
            account_id=p.account_id,
            amount_paise=p.amount_paise,
            direction=p.direction.value,
        )
        for p in canonical
    )
    await session.flush()

    return PostedEntry(
        id=entry.id,
        seq=seq,
        kind=kind,
        idempotency_key=key,
        created_at=created_at,
        prev_hash=prev_hash,
        entry_hash=entry_hash,
        reverses_entry_id=reverses_entry_id,
        payment_request_id=payment_request_id,
        postings=canonical,
        replayed=False,
    )


# --- Accounts -------------------------------------------------------------------------


async def get_or_create_account(
    session: AsyncSession, user_id: int, code: str, account_type: AccountType
) -> int:
    """Idempotent: safe to call concurrently for the same (user, code).

    SELECT first: accounts are created once and then read on every write, so the common
    case is one query. INSERT ... ON CONFLICT DO NOTHING covers two callers creating
    the same account at the same moment.
    """
    lookup = select(Account).where(Account.user_id == user_id, Account.code == code)
    account = await session.scalar(lookup)
    if account is None:
        await session.execute(
            pg_insert(Account)
            .values(user_id=user_id, code=code, type=account_type.value)
            .on_conflict_do_nothing(constraint="uq_accounts_user_code")
        )
        account = await session.scalar(lookup)
    assert account is not None
    if account.type != account_type.value:
        raise InvalidEntry(f"account {code!r} exists with type {account.type}, not {account_type}")
    return account.id


async def _user_accounts(session: AsyncSession, user_id: int) -> tuple[int, int, int]:
    return (
        await get_or_create_account(session, user_id, WALLET, AccountType.ASSET),
        await get_or_create_account(session, user_id, WALLET_HELD, AccountType.ASSET),
        await get_or_create_account(session, user_id, FUNDING, AccountType.EQUITY),
    )


# --- Business operations: thin wrappers that build the right postings -------------------
#
#   fund    : wallet       ↑   funding (equity) ↑        Dr wallet        Cr funding
#   hold    : wallet_held  ↑   wallet           ↓        Dr wallet_held   Cr wallet
#   settle  : agent_spend  ↑   wallet_held      ↓        Dr agent_spend   Cr wallet_held
#   release : wallet       ↑   wallet_held      ↓        Dr wallet        Cr wallet_held


def _pair(debit_id: int, credit_id: int, amount: int) -> list[PostingSpec]:
    return [
        PostingSpec(debit_id, Direction.DEBIT, amount),
        PostingSpec(credit_id, Direction.CREDIT, amount),
    ]


async def fund(
    session: AsyncSession, *, user_id: int, amount_paise: int, idempotency_key: str
) -> PostedEntry:
    wallet, _, funding = await _user_accounts(session, user_id)
    return await post_entry(
        session,
        idempotency_key=idempotency_key,
        kind=EntryKind.FUNDING,
        postings=_pair(wallet, funding, amount_paise),
    )


async def hold(
    session: AsyncSession,
    *,
    user_id: int,
    amount_paise: int,
    idempotency_key: str,
    payment_request_id: int | None = None,
) -> PostedEntry:
    wallet, held, _ = await _user_accounts(session, user_id)
    return await post_entry(
        session,
        idempotency_key=idempotency_key,
        kind=EntryKind.HOLD,
        payment_request_id=payment_request_id,
        postings=_pair(held, wallet, amount_paise),
        non_negative=[wallet],
    )


async def settle(
    session: AsyncSession,
    *,
    user_id: int,
    agent_code: str,
    amount_paise: int,
    idempotency_key: str,
    payment_request_id: int | None = None,
) -> PostedEntry:
    _, held, _ = await _user_accounts(session, user_id)
    spend = await get_or_create_account(
        session, user_id, f"agent_spend:{agent_code}", AccountType.EXPENSE
    )
    return await post_entry(
        session,
        idempotency_key=idempotency_key,
        kind=EntryKind.SETTLE,
        payment_request_id=payment_request_id,
        postings=_pair(spend, held, amount_paise),
        non_negative=[held],
    )


async def release(
    session: AsyncSession,
    *,
    user_id: int,
    amount_paise: int,
    idempotency_key: str,
    payment_request_id: int | None = None,
) -> PostedEntry:
    wallet, held, _ = await _user_accounts(session, user_id)
    return await post_entry(
        session,
        idempotency_key=idempotency_key,
        kind=EntryKind.RELEASE,
        payment_request_id=payment_request_id,
        postings=_pair(wallet, held, amount_paise),
        non_negative=[held],
    )


async def reverse(session: AsyncSession, *, entry_id: int, idempotency_key: str) -> PostedEntry:
    """Correct a mistake by posting the exact opposite entry (the ledger is append-only).

    A reversal may not push any account in the entry below zero. Example: reversing a
    hold whose money was already settled would make `wallet_held` negative, i.e. "un-hold"
    money that is already spent. The settle must be reversed first. Corrections still
    have to respect the books.
    """
    original = await session.get(JournalEntry, entry_id)
    if original is None:
        raise EntryNotFound(f"journal entry {entry_id} does not exist")
    if original.kind == EntryKind.REVERSAL.value:
        raise InvalidEntry("a reversal cannot itself be reversed; post a new entry instead")

    flipped = [
        PostingSpec(
            p.account_id,
            Direction.CREDIT if p.direction is Direction.DEBIT else Direction.DEBIT,
            p.amount_paise,
        )
        for p in (await _load_entry(session, original, replayed=False)).postings
    ]
    # "Already reversed?" is checked inside post_entry *under the lock*, so two concurrent
    # reversals can't both pass. An identical retry returns the original reversal.
    return await post_entry(
        session,
        idempotency_key=idempotency_key,
        kind=EntryKind.REVERSAL,
        postings=flipped,
        reverses_entry_id=entry_id,
        non_negative=[p.account_id for p in flipped],
    )
