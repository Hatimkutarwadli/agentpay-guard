# Progress — read this first in every new session

_Last updated: 2026-12-06_

## Current phase
**Phase 1: Ledger core. DONE** (committed and pushed on `main`; CI result to be confirmed by Hatim).
**Next: Phase 2, Agents, policies, approvals.** Propose the plan and wait for "go" before writing code.

Repo: https://github.com/Hatimkutarwadli/agentpay-guard (private, remote `origin`, branch `main`).
Phase 0 is done (CI green, confirmed 2026-12-05).

## Decisions made
1. **Tooling:** uv + GNU make (winget, in `%LOCALAPPDATA%\Microsoft\WinGet\Links`).
2. **Spec fixes:** all 14 review findings folded into SPEC.md (DESIGN.md S1–S6).
3. **GitHub:** private repo, made public before applying.
4. **Branch:** `main`.
5. Postgres host port **5433** (a local Windows Postgres holds 5432).
6. Phase 1 design decisions: DESIGN.md D1.1–D1.12. Key ones: one global advisory lock per write;
   triggers for append-only plus chain and anchors for detection; accounts are append-only too; reversals
   respect overdraft; `post_entry` never commits (the caller owns the transaction); no balance column.

## Phase 1 acceptance status (all checked by running)
- [x] Property test (Hypothesis): random valid transactions always keep the books balanced, both
      in memory (`test_books_always_balance`) and against Postgres (`test_random_transactions_keep_books_balanced`).
- [x] 500 parallel requests with the same idempotency key → exactly 1 entry / 2 postings
      (`test_500_parallel_duplicates_produce_exactly_one_entry`). A mutation test (lock removed) makes it fail.
- [x] Tampering: editing any old row makes `verify_chain()` fail and report the first bad seq
      (`test_ledger_tamper.py`: amount, account, every entry column, deleted middle row). A full
      rewrite or deleted tail is caught by anchors.
- [x] `make test`: 77 passed on Windows and in a Linux container. `make lint` is clean.

## Known environment issue (Hatim's laptop)
Windows Defender real-time protection and Malwarebytes scan every Python file on import, so a single
`uv run` can spend 10–30 s just importing. Raw Python is also ~4× slower than in the Docker VM.
`make test` takes ~100 s on Windows against ~30–50 s in Linux.
Fix (Hatim, needs admin): add `E:\Projects\agentpay-guard\backend\.venv` and the uv cache
(`%LOCALAPPDATA%\uv`) to the Defender and Malwarebytes exclusions.

Fast test loop in Linux (used during development):
```
MSYS_NO_PATHCONV=1 docker run --rm --network agentpay-guard_default -v "E:/Projects/agentpay-guard:/repo" -w /repo/backend \
  -e UV_PROJECT_ENVIRONMENT=/tmp/venv -e UV_LINK_MODE=copy -e HYPOTHESIS_STORAGE_DIRECTORY=/tmp/hyp \
  -e TEST_DATABASE_URL=postgresql+asyncpg://agentpay:agentpay@postgres:5432/agentpay_test \
  -e TEST_REDIS_URL=redis://redis:6379/1 ghcr.io/astral-sh/uv:python3.12-bookworm-slim \
  sh -c "uv sync --locked -q && uv run pytest -q -p no:cacheprovider"
```

## Waiting on Hatim
- Confirm the CI run for the Phase 1 commit is green.
- "go" on the Phase 2 plan, once proposed.
- Optional: the antivirus exclusions above; `winget install GitHub.cli` + `gh auth login` so Claude can watch CI.

## Notes for Phase 2
- Ledger API to build on: `app/ledger/service.py`: `hold / settle / release / reverse / account_balance`,
  plus `post_entry(..., non_negative=...)`. All run inside the caller's transaction.
- The budget check needs "settled spend + active holds" per period. Phase 3 links holds to payment requests
  (add `payment_request_id` to journal_entries then; it's not in the Phase 1 schema).
- SPEC §6 "Evaluation rules" pins down the policy semantics (calendar weeks, precedence, fail-closed Redis, ...).
- Policy engine must be pure: `evaluate(policy, request, merchant, usage, now)`.

## How to run
```
make up        # Postgres :5433 + Redis :6379
make install   # uv sync
make migrate   # dev DB → 0002
make test
make verify-chain
make dev       # http://localhost:8000/health
```
