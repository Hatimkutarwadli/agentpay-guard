# Progress — read this first in every new session

_Last updated: 2026-12-05_

## Current phase
**Phase 0: Setup. DONE**, pushed to the private repo https://github.com/Hatimkutarwadli/agentpay-guard
(remote `origin`, branch `main`). The first GitHub Actions run needs checking: Claude can't read a
private repo's Actions without `gh` or a token, so Hatim checks the Actions tab.
**Next: Phase 1, Ledger core.** Propose the plan and wait for "go" before writing code.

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
- [ ] `make test` passes **in GitHub Actions**. Pushed 2026-12-05; waiting for Hatim to confirm the run is green.

## Waiting on Hatim
- Confirm the CI run on the Actions tab is green (or paste the error).
- Optional: `winget install GitHub.cli` + `gh auth login`, so Claude can watch CI itself.

## Phase 1 notes (for when it starts)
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
