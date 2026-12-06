# AgentPay Guard

A guardrail and payment layer for AI agents. Agents can pay on your behalf through an MCP tool,
but only inside plain-English spending mandates you set. Every payment is recorded in a
tamper-evident double-entry ledger, and you can revoke an agent's access at any time.

> **Status:** Phase 1 (ledger core) complete. See [`docs/SPEC.md`](docs/SPEC.md) for the full
> plan and [`docs/DESIGN.md`](docs/DESIGN.md) for design decisions.

## Quick start

Requirements: Docker Desktop, [uv](https://docs.astral.sh/uv/), GNU make.

```bash
cp .env.example .env     # optional: the defaults already work
make install             # Python 3.12 + dependencies (uv)
make up                  # Postgres 16 (+pgvector) on :5433, Redis 7 on :6379
make migrate             # apply database migrations
make test                # run the test suite
make dev                 # API on http://localhost:8000  ->  GET /health
make verify-chain        # verify the ledger hash chain + published anchors
make anchor              # anchor today's ledger head and export it outside the DB
make bench               # ledger benchmark (uses the test database)
```

## The ledger (Phase 1)
- **Double-entry:** every entry's debits equal its credits. Enforced in Python *and* by a deferred
  Postgres constraint trigger at COMMIT.
- **Append-only:** UPDATE / DELETE / TRUNCATE on ledger tables are rejected by triggers. Mistakes are
  fixed with reversing entries.
- **Hash-chained:** `entry_hash = sha256(prev_hash + canonical_json(entry + postings))`, so
  `verify_chain()` names the first tampered entry.
- **Anchored:** daily chain fingerprints are exported outside the database, which catches even a
  full chain rewrite or a deleted tail.
- **Idempotent and race-free:** one advisory lock per write, so seq is gapless and duplicate keys
  return the original result (or a conflict, if the payload differs).

### Measured
| Metric | Result |
|---|---|
| 500 parallel requests, same idempotency key | **exactly 1 entry, 2 postings** |
| 200 parallel ₹10 holds on a ₹1,000 wallet | **exactly 100 succeed, balance ₹0, seq 1..101 with no gaps** |
| Tampering: edit an old row / delete a middle row | detected; first bad seq reported |
| Tampering: full chain rewrite / deleted tail | chain check fooled, **anchor check catches it** |
| Property tests (Hypothesis) | books balance for every random sequence tried |
| Ledger writes (1 writer / 20 writers)\* | ~49 / ~61 entries/s |
| `verify_chain` over 10,000 entries\* | ~1–2.4 s |

\* Busy Windows laptop, Postgres in Docker, single Python process. Each write spends only ~5–11 ms
in the database; the rest is Python CPU. See `docs/DESIGN.md` D1.12 for the analysis.

## Tech stack
Python 3.12 · FastAPI · SQLAlchemy 2 (async) · Alembic · PostgreSQL 16 + pgvector · Redis ·
pytest · Docker Compose · GitHub Actions
