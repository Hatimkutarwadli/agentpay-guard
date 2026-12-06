"""Ledger admin commands.

uv run python -m app.ledger.cli verify              # check the hash chain + published anchors
uv run python -m app.ledger.cli anchor [YYYY-MM-DD] # anchor a day (default: today) and export it
"""

import argparse
import asyncio
import sys
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from app.config import Settings
from app.db import make_engine, make_sessionmaker
from app.ledger.verify import (
    AnchorRecord,
    create_anchor,
    load_exported_anchors,
    verify_against_anchors,
    verify_chain,
)


async def _verify(settings: Settings, anchors: list[AnchorRecord]) -> int:
    engine = make_engine(settings.database_url)
    try:
        async with make_sessionmaker(engine)() as s:
            chain = await verify_chain(s)
            anchored = await verify_against_anchors(s, anchors)
    finally:
        await engine.dispose()

    if chain.ok:
        print(
            f"chain OK: {chain.entries_checked} entries, head #{chain.head_seq} "
            f"{chain.head_hash[:16]}..."
        )
    else:
        print(f"chain BROKEN at seq {chain.first_bad_seq}: {chain.reason}")
    if anchored.ok:
        print(f"anchors OK: {anchored.anchors_checked} checked")
    else:
        print(f"anchor FAILED for {anchored.failed_date}: {anchored.reason}")
    return 0 if chain.ok and anchored.ok else 1


async def _anchor(settings: Settings, day: date) -> int:
    engine = make_engine(settings.database_url)
    try:
        async with make_sessionmaker(engine)() as s, s.begin():
            record = await create_anchor(
                s, day, tz=settings.ledger_timezone, export_dir=Path(settings.anchor_export_dir)
            )
    finally:
        await engine.dispose()
    if record is None:
        print(f"no ledger entries by the end of {day}; nothing to anchor")
    else:
        print(f"anchored {record.anchor_date}: seq {record.last_seq} {record.root_hash[:16]}...")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(prog="ledger")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("verify")
    p_anchor = sub.add_parser("anchor")
    p_anchor.add_argument("day", nargs="?", type=date.fromisoformat)
    args = parser.parse_args()

    settings = Settings()
    if args.cmd == "verify":
        # Read the published anchor files before entering async code (file I/O blocks).
        export_dir = Path(settings.anchor_export_dir)
        anchors = load_exported_anchors(export_dir) if export_dir.exists() else []
        return asyncio.run(_verify(settings, anchors))
    day = args.day or datetime.now(ZoneInfo(settings.ledger_timezone)).date()
    return asyncio.run(_anchor(settings, day))


if __name__ == "__main__":
    sys.exit(main())
