# Progress — read this first in every new session

_Last updated: 2026-12-07_

## Current phase
**Phase 2: Agents, policies, approvals. DONE** (committed and pushed on `main`; CI green).
**Next: Phase 3** (execution: simulated rail + Razorpay test mode, settle/release, webhooks). Not started:
propose a plan and wait for "go".

Repo: https://github.com/Hatimkutarwadli/agentpay-guard (private, remote `origin`, branch `main`).
Phases 0, 1 and 2 are done; CI green for all (Phase 2 confirmed by Hatim 2026-12-07).

## Decisions made
1. **Tooling:** uv + GNU make (winget, in `%LOCALAPPDATA%\Microsoft\WinGet\Links`).
2. **Spec fixes:** all 14 review findings folded into SPEC.md (DESIGN.md S1–S6).
3. **GitHub:** private repo, made public before applying.
4. **Branch:** `main`.
5. Postgres host port **5433** (a local Windows Postgres holds 5432).
6. Phase 1 design: DESIGN.md D1.1–D1.12.
7. Phase 2 scope (Hatim, 2026-12-07): (A) payment_requests + decide-and-hold moved into Phase 2;
   (B) pending requests hold money; (C) owner endpoints use `ADMIN_API_KEY`; (D) over budget = block.
   Design: DESIGN.md D2.1–D2.12.

## Phase 2 acceptance status (all checked by running)
- [x] 30+ policy test cases pass: `test_policy_engine.py` has 44 tests (36 table-driven rule cases,
      plus determinism, reasons citing numbers, naive-time rejection, rupee formatting).
- [x] Revoked tokens fail immediately: `test_revoked_token_fails_on_the_very_next_request`, and on the
      real dev server (revoke → next `/v1/limits` is 401).
- [x] Expired approvals can't be executed: `test_expired_approval_cannot_be_executed` (and the hold is
      released), plus approving after the 15 min expiry fails.
- [x] Extra checks: 20 parallel ₹100 vs ₹300 budget → exactly 3 allowed (`test_budget_race.py`; fails
      with the per-agent lock removed); prompt-injection purposes give identical decisions; Redis down → 503.
- [x] Full suite: **214 passed** in the Linux container (2026-12-07). `make lint` clean.
      Not re-run on Windows this phase (slow because of antivirus; CI runs Linux).

## What exists after Phase 2 (where to look)
- `app/agents/`: tokens (hashed, scoped, expiring, revocable) and authentication.
- `app/policy/`: `model.py` (strict Pydantic policy), `periods.py`, `engine.py` (pure `evaluate()`), `service.py` (draft → confirm → active).
- `app/payments/`: `models.py` (payment_requests, approvals), `service.py` (`submit`, `approve`, `reject`,
  `expire_due`, `begin_execution`, `remaining_budget`).
- `app/api/`: `agent_routes.py` (`/v1/...`, bearer token), `admin_routes.py` (`/admin/...`, `X-Admin-Key`), `deps.py`.
- `app/ratelimit.py`, `app/merchants.py` (demo merchants), `app/seed.py`.
- Migration `0003_agents_policies_approvals.py`.

## Notes for Phase 3
- `begin_execution(session, pr_id, now)` is the hand-off point: it marks the request `executing` and
  the approval `consumed`. Phase 3 calls the rail after it, then `settle` (key `pr:{id}:settle`) or
  `release` (`pr:{id}:release`, already used by reject/expire), passing `payment_request_id`.
- Usage counts holds − releases, so settled money keeps counting against the budget (correct). A
  failed payment must *release*, which gives the budget back.
- Request states still to add in Phase 3: `succeeded`, `failed` (check constraint in migration 0003
  must be extended).
- State changes are returned, not raised (DESIGN D2.9). Keep that pattern for execution outcomes.

## Known environment issue (Hatim's laptop)
Windows Defender and Malwarebytes scan every Python file on import (10–30 s per `uv run`). Fix (Hatim,
needs admin): exclude `E:\Projects\agentpay-guard\backend\.venv` and `%LOCALAPPDATA%\uv`.
The Windows console can't print ₹ (cp1252): CLI output uses "Rs".

Fast test loop in Linux (used during development):
```
MSYS_NO_PATHCONV=1 docker run --rm --network agentpay-guard_default -v "E:/Projects/agentpay-guard:/repo" -w /repo/backend \
  -e UV_PROJECT_ENVIRONMENT=/tmp/venv -e UV_LINK_MODE=copy -e HYPOTHESIS_STORAGE_DIRECTORY=/tmp/hyp \
  -e TEST_DATABASE_URL=postgresql+asyncpg://agentpay:agentpay@postgres:5432/agentpay_test \
  -e TEST_REDIS_URL=redis://redis:6379/1 ghcr.io/astral-sh/uv:python3.12-bookworm-slim \
  sh -c "uv sync --locked -q && uv run pytest -q -p no:cacheprovider"
```

## Waiting on Hatim
- Commit history was rewritten on 2026-12-07 to remove Claude co-author trailers (force-pushed).
  Any other clone must `git fetch && git reset --hard origin/main`.
- "Start phase 3" when ready.
- Optional: antivirus exclusions; `winget install GitHub.cli` + `gh auth login` so Claude can watch CI.

## How to run
```
make up        # Postgres :5433 + Redis :6379 (Docker Desktop must be running)
make install   # uv sync
make migrate   # dev DB → 0003
make seed      # demo user + merchants + ₹1,000 (prints user_id and merchant ids)
make test
make dev       # http://localhost:8000/docs  (admin key: dev-admin-key-change-me)
make verify-chain
```
