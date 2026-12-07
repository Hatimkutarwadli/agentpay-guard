"""Regression: entry points that import only the ledger must still see every table.

`make seed` crashed with NoReferencedTableError because journal_entries.payment_request_id
references payment_requests, and nothing had imported that model. The test suite missed it
because conftest imports app.models. So this test uses a fresh interpreter.
"""

import subprocess
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent

SCRIPT = """
from app.db import make_engine
from app.ledger.models import JournalEntry
make_engine("postgresql+asyncpg://u:p@localhost:1/x")  # no connection is made
fk = next(iter(JournalEntry.__table__.c.payment_request_id.foreign_keys))
print(fk.column)
"""


def test_ledger_only_entry_point_resolves_all_foreign_keys():
    out = subprocess.run(
        [sys.executable, "-c", SCRIPT], cwd=BACKEND, capture_output=True, text=True, timeout=120
    )
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "payment_requests.id"
