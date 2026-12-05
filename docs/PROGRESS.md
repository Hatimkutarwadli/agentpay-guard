# Progress — read this first in every new session

_Last updated: 2026-12-05_

## Current phase
**Phase 0: Setup. DONE** (CI green on GitHub, confirmed by Hatim 2026-12-05).
Repo: https://github.com/Hatimkutarwadli/agentpay-guard (private, remote `origin`, branch `main`).
**Phase 1: Ledger core. Plan proposed in chat 2026-12-05, waiting for "go".** The plan is summarised under "Phase 1 notes" below.

## Decisions made (2026-12-05)
1. **Tooling:** uv + GNU make, both installed via winget (in `%LOCALAPPDATA%\Microsoft\WinGet\Links`).
2. **Spec fixes:** all 14 review findings folded into SPEC.md. Reasons are in DESIGN.md (S1–S6).
3. **GitHub:** private repo https://github.com/Hatimkutarwadli/agentpay-guard, made public before applying.
4. **Branch:** `main` (renamed from master).
5. Postgres host port is **5433**, because a local Windows Postgres service occupies 5432.

## Phase 0 acceptance status
- [x] `/health` returns OK. Checked with a real server: 200 `{"status":"ok","db":"ok","redis":"ok"}`;
      with Redis stopped → 503; after restarting Redis → 200 again.
- [x] `make test` passes locally on Windows (5 tests).
- [x] The CI steps pass in a clean Linux container (`uv sync --locked`, `make lint`, `make test`).
- [x] `make test` passes in GitHub Actions (green, confirmed by Hatim).

## Waiting on Hatim
- "go" on the Phase 1 plan (or changes to it).
- Optional: `winget install GitHub.cli` + `gh auth login`, so Claude can watch CI itself.

## Phase 1 notes (plan proposed; not started)
- Tables: users (minimal), accounts, journal_entries, postings, daily_anchors (migration 0002).
- DB guards: deferred constraint trigger (each entry balances, has >= 2 postings); BEFORE UPDATE/DELETE/TRUNCATE
  triggers make everything append-only; CHECK amount > 0.
- Write path: post_entry() → advisory lock → idempotency check → overdraft check → read chain head → insert seq+1.
- verify_chain() reports the first bad seq and the reason; anchors are exported to a JSON file (ANCHOR_EXPORT_DIR),
  with verify_against_anchors().
- Test cleanup uses session_replication_role=replica (the docker/CI user is a superuser).
- Holds model: hold / settle / release postings (SPEC §5 notes).
- Gapless seq under `pg_advisory_xact_lock`; the hash covers the sorted postings; anchors are exported outside the DB.
- Ledger-level idempotency key + request_hash → 409 on a mismatch.
- Add `hypothesis` as a dev dependency then (not before).
- Property tests: keep the DB-backed ones few. Test the pure balancing logic in memory.

## How to run
```
make up        # Postgres :5433 + Redis :6379
make install   # uv sync
make migrate
make test
make dev       # http://localhost:8000/health
```
