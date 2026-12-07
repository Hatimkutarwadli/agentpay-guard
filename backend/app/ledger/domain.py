"""Pure ledger logic: no database, no I/O. Easy to unit-test and property-test.

Key ideas
---------
* Money is an integer number of paise. Floats and bools are rejected (in Python,
  `True` is an `int` subclass, so `isinstance(True, int)` is True; we check the exact type).
* A journal entry is a set of postings. Each posting moves a positive amount to the
  debit or credit side of one account. An entry is valid only if debits == credits.
* Each entry's hash covers the previous entry's hash plus a canonical JSON encoding of
  the entry *including its postings*, so changing any amount breaks the chain.
"""

import hashlib
import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum

GENESIS_HASH = "0" * 64
MAX_IDEMPOTENCY_KEY_LEN = 200


class Direction(StrEnum):
    DEBIT = "debit"
    CREDIT = "credit"


class AccountType(StrEnum):
    ASSET = "asset"
    LIABILITY = "liability"
    EQUITY = "equity"
    EXPENSE = "expense"
    INCOME = "income"


# Asset and expense balances grow with debits; the others grow with credits.
DEBIT_NORMAL = {AccountType.ASSET, AccountType.EXPENSE}


class EntryKind(StrEnum):
    FUNDING = "funding"  # money enters the user's wallet (demo top-up)
    HOLD = "hold"  # reserve money for a payment in progress
    SETTLE = "settle"  # the payment went through: reserved money becomes spend
    RELEASE = "release"  # the payment failed or was cancelled: reserved money comes back
    REVERSAL = "reversal"  # correct a mistake by posting the exact opposite entry


class InvalidEntry(ValueError):
    """The entry breaks a ledger rule (unbalanced, bad amount, too few postings, ...)."""


@dataclass(frozen=True, order=True)
class PostingSpec:
    """One line of a journal entry: `amount_paise` on the `direction` side of an account."""

    account_id: int
    direction: Direction
    amount_paise: int


def _is_strict_int(value: object) -> bool:
    return type(value) is int  # excludes bool, float, Decimal, str


def validate_idempotency_key(key: object) -> str:
    if not isinstance(key, str) or not key.strip():
        raise InvalidEntry("idempotency_key must be a non-empty string")
    if len(key) > MAX_IDEMPOTENCY_KEY_LEN:
        raise InvalidEntry(f"idempotency_key longer than {MAX_IDEMPOTENCY_KEY_LEN} characters")
    return key


def validate_postings(postings: Iterable[PostingSpec]) -> tuple[PostingSpec, ...]:
    """Check the double-entry rules and return the postings in canonical (sorted) order."""
    postings = tuple(postings)
    if len(postings) < 2:
        raise InvalidEntry(f"an entry needs at least 2 postings, got {len(postings)}")

    debits = credits = 0
    for p in postings:
        if not isinstance(p, PostingSpec):
            raise InvalidEntry(f"expected PostingSpec, got {type(p).__name__}")
        if not _is_strict_int(p.account_id) or p.account_id <= 0:
            raise InvalidEntry(f"account_id must be a positive int, got {p.account_id!r}")
        if not _is_strict_int(p.amount_paise):
            raise InvalidEntry(
                f"amount_paise must be an integer number of paise, got {p.amount_paise!r} "
                f"({type(p.amount_paise).__name__})"
            )
        if p.amount_paise <= 0:
            raise InvalidEntry(f"amount_paise must be > 0, got {p.amount_paise}")
        if not isinstance(p.direction, Direction):
            raise InvalidEntry(f"direction must be a Direction, got {p.direction!r}")
        if p.direction is Direction.DEBIT:
            debits += p.amount_paise
        else:
            credits += p.amount_paise

    if debits != credits:
        raise InvalidEntry(f"unbalanced entry: debits {debits} != credits {credits}")
    return tuple(sorted(postings))


def canonical_json(obj: object) -> str:
    """Deterministic JSON: sorted keys, no whitespace, ASCII only.

    The same logical entry always produces the same bytes, so it always produces the same hash.
    Only ints and strings go in, never floats, so there are no rounding surprises.
    """
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def _postings_payload(postings: Sequence[PostingSpec]) -> list[dict[str, object]]:
    return [
        {"account_id": p.account_id, "direction": p.direction.value, "amount_paise": p.amount_paise}
        for p in sorted(postings)
    ]


def format_timestamp(ts: datetime) -> str:
    """UTC, microsecond precision: exactly what Postgres `timestamptz` stores."""
    if ts.tzinfo is None:
        raise ValueError("timestamps must be timezone-aware")
    return ts.astimezone(UTC).isoformat(timespec="microseconds")


def compute_request_hash(
    kind: EntryKind,
    postings: Sequence[PostingSpec],
    reverses_entry_id: int | None,
    payment_request_id: int | None = None,
) -> str:
    """Fingerprint of *what was asked for*. Used to tell an honest retry (same payload)
    from a client bug that reuses an idempotency key for a different request."""
    payload = {
        "kind": kind.value,
        "postings": _postings_payload(postings),
        "reverses_entry_id": reverses_entry_id,
        "payment_request_id": payment_request_id,
    }
    return hashlib.sha256(canonical_json(payload).encode()).hexdigest()


def compute_entry_hash(
    *,
    prev_hash: str,
    seq: int,
    kind: EntryKind,
    idempotency_key: str,
    created_at: datetime,
    reverses_entry_id: int | None,
    postings: Sequence[PostingSpec],
    payment_request_id: int | None = None,
) -> str:
    """entry_hash = sha256(prev_hash + canonical_json(entry including postings)).

    `payment_request_id` is hashed too: re-pointing a hold at a different payment request
    (e.g. to dodge a budget) breaks the chain.
    """
    body = {
        "seq": seq,
        "kind": kind.value,
        "idempotency_key": idempotency_key,
        "created_at": format_timestamp(created_at),
        "reverses_entry_id": reverses_entry_id,
        "payment_request_id": payment_request_id,
        "postings": _postings_payload(postings),
    }
    return hashlib.sha256((prev_hash + canonical_json(body)).encode()).hexdigest()


def signed_amount(direction: Direction, amount_paise: int) -> int:
    """+amount for a debit, -amount for a credit. Summing these over *all* accounts
    must always give 0. That is the double-entry invariant."""
    return amount_paise if direction is Direction.DEBIT else -amount_paise


def normal_balance(account_type: AccountType, debit_minus_credit: int) -> int:
    """Balance shown to humans: positive means 'has money' for an asset,
    'has spent' for an expense, 'owes / has contributed' for the credit-normal types."""
    return debit_minus_credit if account_type in DEBIT_NORMAL else -debit_minus_credit
