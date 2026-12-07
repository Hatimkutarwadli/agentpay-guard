"""Tamper evidence: chain verification and daily anchors.

Two layers, because each catches what the other can't:

* `verify_chain()` recomputes every hash from the stored rows. It catches anyone who edits
  or deletes rows *without* recomputing the chain: a changed amount, a deleted entry.
* Anchors catch someone who *does* recompute the whole chain (e.g. a DB superuser), or who
  deletes the newest entries. Once a day we record "entry #N had hash H" and export it
  **outside the database**. A rewritten chain can't reproduce H at seq N.
"""

import json
from collections import defaultdict
from dataclasses import asdict, dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ledger.domain import (
    GENESIS_HASH,
    Direction,
    EntryKind,
    InvalidEntry,
    PostingSpec,
    compute_entry_hash,
    validate_postings,
)
from app.ledger.models import DailyAnchor, JournalEntry, Posting


@dataclass(frozen=True)
class ChainReport:
    ok: bool
    entries_checked: int
    first_bad_seq: int | None = None
    reason: str | None = None
    head_seq: int = 0
    head_hash: str = GENESIS_HASH


async def verify_chain(session: AsyncSession) -> ChainReport:
    """Walk the chain in seq order and report the first entry that doesn't check out."""
    entries = (await session.scalars(select(JournalEntry).order_by(JournalEntry.seq))).all()
    postings_by_entry: dict[int, list[PostingSpec]] = defaultdict(list)
    for p in await session.scalars(select(Posting)):
        postings_by_entry[p.journal_entry_id].append(
            PostingSpec(p.account_id, Direction(p.direction), p.amount_paise)
        )

    expected_seq, prev_hash = 1, GENESIS_HASH
    for checked, e in enumerate(entries):
        problem = _check_entry(e, postings_by_entry.get(e.id, []), expected_seq, prev_hash)
        if problem is not None:
            bad_seq, reason = problem
            return ChainReport(False, checked, bad_seq, reason, expected_seq - 1, prev_hash)
        expected_seq, prev_hash = e.seq + 1, e.entry_hash

    return ChainReport(True, len(entries), head_seq=expected_seq - 1, head_hash=prev_hash)


def _check_entry(
    e: JournalEntry, postings: list[PostingSpec], expected_seq: int, prev_hash: str
) -> tuple[int, str] | None:
    """Return (bad_seq, reason) if this entry breaks the chain, else None."""
    if e.seq != expected_seq:
        return expected_seq, f"seq {expected_seq} is missing (found {e.seq} next)"
    if e.prev_hash != prev_hash:
        return e.seq, "prev_hash does not match the previous entry's hash"
    try:
        validate_postings(postings)
    except InvalidEntry as exc:
        return e.seq, f"postings invalid: {exc}"
    recomputed = compute_entry_hash(
        prev_hash=e.prev_hash,
        seq=e.seq,
        kind=EntryKind(e.kind),
        idempotency_key=e.idempotency_key,
        created_at=e.created_at,
        reverses_entry_id=e.reverses_entry_id,
        postings=postings,
        payment_request_id=e.payment_request_id,
    )
    if recomputed != e.entry_hash:
        return e.seq, "entry_hash mismatch: the entry or its postings were modified"
    return None


# --- Daily anchors ------------------------------------------------------------------------


@dataclass(frozen=True)
class AnchorRecord:
    anchor_date: str  # ISO date
    last_seq: int
    root_hash: str


def _end_of_day(day: date, tz: str) -> datetime:
    return datetime.combine(day + timedelta(days=1), time(0), tzinfo=ZoneInfo(tz))


async def create_anchor(
    session: AsyncSession, day: date, *, tz: str, export_dir: Path | None
) -> AnchorRecord | None:
    """Record the chain head as of the end of `day` (in `tz`) and export it.

    Idempotent: anchoring the same day twice returns the first anchor (anchors are
    append-only too). Returns None if there were no entries by the end of that day.
    """
    existing = await session.get(DailyAnchor, day)
    if existing is None:
        head = (
            await session.execute(
                select(JournalEntry.seq, JournalEntry.entry_hash)
                .where(JournalEntry.created_at < _end_of_day(day, tz))
                .order_by(JournalEntry.seq.desc())
                .limit(1)
            )
        ).first()
        if head is None:
            return None
        existing = DailyAnchor(anchor_date=day, last_seq=head.seq, root_hash=head.entry_hash)
        session.add(existing)
        await session.flush()

    record = AnchorRecord(existing.anchor_date.isoformat(), existing.last_seq, existing.root_hash)
    if export_dir is not None:
        export_anchor(record, export_dir)
    return record


def export_anchor(record: AnchorRecord, export_dir: Path) -> Path:
    """Write the anchor to `<dir>/<date>.json`. Never overwrites: a published anchor is final.

    In deployment this directory is a separate git repo that gets pushed, so the anchors
    live somewhere a database admin can't silently rewrite.
    """
    export_dir.mkdir(parents=True, exist_ok=True)
    path = export_dir / f"{record.anchor_date}.json"
    if not path.exists():
        path.write_text(json.dumps(asdict(record), indent=2) + "\n", encoding="utf-8")
    return path


def load_exported_anchors(export_dir: Path) -> list[AnchorRecord]:
    return [
        AnchorRecord(**json.loads(p.read_text(encoding="utf-8")))
        for p in sorted(export_dir.glob("*.json"))
    ]


@dataclass(frozen=True)
class AnchorReport:
    ok: bool
    anchors_checked: int
    failed_date: str | None = None
    reason: str | None = None


async def verify_against_anchors(
    session: AsyncSession, anchors: list[AnchorRecord]
) -> AnchorReport:
    """Check that, for every published anchor, entry #last_seq still has root_hash."""
    for checked, a in enumerate(anchors):
        stored = await session.scalar(
            select(JournalEntry.entry_hash).where(JournalEntry.seq == a.last_seq)
        )
        if stored is None:
            return AnchorReport(
                False, checked, a.anchor_date, f"entry #{a.last_seq} no longer exists"
            )
        if stored != a.root_hash:
            return AnchorReport(
                False,
                checked,
                a.anchor_date,
                f"entry #{a.last_seq} hash differs from the published anchor "
                "(history was rewritten)",
            )
    return AnchorReport(True, len(anchors))
