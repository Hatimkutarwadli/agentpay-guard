"""Pure ledger rules: no database. Fast, so they can explore many inputs."""

from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from app.ledger.domain import (
    GENESIS_HASH,
    Direction,
    EntryKind,
    InvalidEntry,
    PostingSpec,
    canonical_json,
    compute_entry_hash,
    compute_request_hash,
    signed_amount,
    validate_idempotency_key,
    validate_postings,
)

D, C = Direction.DEBIT, Direction.CREDIT


def pair(amount, a=1, b=2):
    return [PostingSpec(a, D, amount), PostingSpec(b, C, amount)]


# --- Validation ---------------------------------------------------------------------------


def test_balanced_pair_is_valid():
    assert len(validate_postings(pair(100))) == 2


def test_split_entry_is_valid():
    # One debit balanced by two credits is fine: 300 = 100 + 200.
    validate_postings([PostingSpec(1, D, 300), PostingSpec(2, C, 100), PostingSpec(3, C, 200)])


@pytest.mark.parametrize(
    "postings, message",
    [
        ([PostingSpec(1, D, 100), PostingSpec(2, C, 99)], "unbalanced"),
        ([PostingSpec(1, D, 100)], "at least 2"),
        ([], "at least 2"),
        (pair(0), "> 0"),
        (pair(-100), "> 0"),
        (pair(100.0), "integer number of paise"),  # float
        (pair(Decimal("100")), "integer number of paise"),  # Decimal
        (pair("100"), "integer number of paise"),  # string
        (pair(True), "integer number of paise"),  # bool is an int subclass in Python!
        ([PostingSpec(1, "debit", 5), PostingSpec(2, C, 5)], "direction"),  # raw string
        ([PostingSpec(0, D, 5), PostingSpec(2, C, 5)], "account_id"),
    ],
)
def test_invalid_entries_are_rejected(postings, message):
    with pytest.raises(InvalidEntry, match=message):
        validate_postings(postings)


@pytest.mark.parametrize("key", ["", "   ", None, 123, "x" * 201])
def test_bad_idempotency_keys_are_rejected(key):
    with pytest.raises(InvalidEntry):
        validate_idempotency_key(key)


# --- Hashing ------------------------------------------------------------------------------

TS = datetime(2026, 12, 5, 21, 0, 0, 123456, tzinfo=UTC)


def entry_hash(**overrides):
    args = dict(
        prev_hash=GENESIS_HASH,
        seq=1,
        kind=EntryKind.HOLD,
        idempotency_key="k1",
        created_at=TS,
        reverses_entry_id=None,
        postings=pair(12000),
    )
    args.update(overrides)
    return compute_entry_hash(**args)


def test_canonical_json_ignores_key_order():
    assert canonical_json({"b": 1, "a": 2}) == canonical_json({"a": 2, "b": 1}) == '{"a":2,"b":1}'


def test_entry_hash_ignores_posting_order():
    reordered = list(reversed(pair(12000)))
    assert entry_hash() == entry_hash(postings=reordered)


def test_entry_hash_ignores_timezone_representation():
    # Same instant written in IST: the hash must not change.
    ist = TS.astimezone(timezone(timedelta(hours=5, minutes=30)))
    assert entry_hash() == entry_hash(created_at=ist)


@pytest.mark.parametrize(
    "change",
    [
        {"prev_hash": "f" * 64},
        {"seq": 2},
        {"kind": EntryKind.SETTLE},
        {"idempotency_key": "k2"},
        {"created_at": TS + timedelta(microseconds=1)},
        {"reverses_entry_id": 7},
        {"postings": pair(12001)},  # one paisa more
        {"postings": pair(12000, a=9)},  # different account
    ],
)
def test_entry_hash_changes_when_anything_changes(change):
    assert entry_hash(**change) != entry_hash()


def test_naive_timestamps_are_rejected():
    with pytest.raises(ValueError):
        entry_hash(created_at=datetime(2026, 12, 5))


def test_request_hash_differs_for_different_amounts():
    assert compute_request_hash(EntryKind.HOLD, pair(100), None) != compute_request_hash(
        EntryKind.HOLD, pair(101), None
    )


# --- Property test: the double-entry invariant --------------------------------------------
#
# Generate random *candidate* entries (some balanced, some not). The validator must accept
# exactly the balanced ones, and after applying every accepted entry the books must
# balance: total debits == total credits, i.e. all signed balances sum to zero.

account_ids = st.integers(min_value=1, max_value=6)
amounts = st.integers(min_value=1, max_value=10**12)  # up to ₹1,000 crore per line
postings_st = st.builds(PostingSpec, account_ids, st.sampled_from([D, C]), amounts)


@st.composite
def balanced_entry(draw):
    """A random valid entry: random postings, plus one posting that makes them balance.

    (A first version split totals with `st.sets` and tripped Hypothesis' "too slow"
    health check. Adding one balancing line is simpler and cheap to generate.)
    """
    lines = draw(st.lists(postings_st, min_size=1, max_size=5))
    diff = sum(signed_amount(p.direction, p.amount_paise) for p in lines)
    if diff > 0:
        lines.append(PostingSpec(draw(account_ids), C, diff))
    elif diff < 0:
        lines.append(PostingSpec(draw(account_ids), D, -diff))
    else:  # already balanced; make sure there are at least 2 lines
        amount = draw(amounts)
        lines += [
            PostingSpec(draw(account_ids), D, amount),
            PostingSpec(draw(account_ids), C, amount),
        ]
    return lines


candidate_entry = st.one_of(balanced_entry(), st.lists(postings_st, min_size=0, max_size=6))


@given(st.lists(candidate_entry, max_size=40))
def test_books_always_balance(entries):
    balances: dict[int, int] = {}
    for postings in entries:
        debits = sum(p.amount_paise for p in postings if p.direction is D)
        credits = sum(p.amount_paise for p in postings if p.direction is C)
        should_be_valid = len(postings) >= 2 and debits == credits
        try:
            validate_postings(postings)
            accepted = True
        except InvalidEntry:
            accepted = False
        assert accepted == should_be_valid

        if accepted:
            for p in postings:
                balances[p.account_id] = balances.get(p.account_id, 0) + signed_amount(
                    p.direction, p.amount_paise
                )
        assert sum(balances.values()) == 0
