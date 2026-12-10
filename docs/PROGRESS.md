# Progress — read this first in every new session

_Last updated: 2026-12-10_

## Current phase
**Phase 3: Payment orchestration + rails. DONE** (2026-12-10; committed and pushed on `main`; CI result to be
confirmed by Hatim).
**Next: Phase 4** (MCP server + demo store). Not started: propose a plan and wait for "go".

Repo: https://github.com/Hatimkutarwadli/agentpay-guard (private, remote `origin`, branch `main`).
Phases 0–2 done, CI green (Phase 2 confirmed by Hatim 2026-12-07).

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
8. Phase 3 (Hatim, 2026-12-07): (A) job queue = the payment_requests table (SKIP LOCKED), not Redis;
   (B) Razorpay adapter tested against a mocked server only (RazorpayX Payouts); (C) keep state names,
   add settled/failed. Design: DESIGN.md D3.1–D3.11 (D3.10 revocation at execution, D3.11 code-review fixes).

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

## What Phase 3 added
- `app/rails/`: `base.py` (Rail interface, statuses, errors), `simulated.py` (SimulatedRail + verifier),
  `razorpay.py` (RazorpayX Payouts, test keys only), `__init__.py` (build from settings; only the active
  rail gets a webhook verifier).
- `app/payments/execution.py` (state machine, `apply_rail_status`, `record_webhook`),
  `app/payments/executor.py` (worker: claim/execute, reconcile, loop), `app/api/webhook_routes.py`.
- Migration `0004_execution.py` (payment_attempts, webhook_events, settled/failed states).

## Phase 3 acceptance status (all checked by running)
- [x] Duplicate webhooks don't double-settle: `test_10_parallel_copies_of_the_same_webhook_settle_once`
      (1 applied, 9 duplicates, exactly 1 settle entry), `test_same_outcome_under_a_new_event_id_is_no_change`.
- [x] Out-of-order webhooks don't double-settle: `test_every_delivery_order_ends_settled_once` (all 6 orders)
      and `test_failed_payment_in_any_order_releases_once`.
- [x] A failed payment releases its hold: `test_failed_payment_releases_the_hold` (wallet back to ₹1,000,
      spend ₹0, budget used back to 0).
- [x] Real dev server with the worker on: ₹120 settled and a declined ₹50.13 failed in ~1.4 s, no manual
      steps; dev chain verifies.
- [x] Full suite in the Linux container: **273 passed** (2026-12-10); Phase 3 tests 3 runs in a row green. `make lint` clean.

## How Phase 3 was built (parallel sessions, 2026-12-10)
Hatim asked for 2–3 sessions at once. Rules used so nothing broke: each session owned different files
(docs session: DESIGN/INTERVIEW_PREP/README; review session: read-only; main session: code + SPEC/CLAUDE/
PROGRESS), and only the main session ran tests (the test DB is wiped between tests, so two runs at once
would corrupt each other). The review found 8 issues, all checked and fixed with tests (DESIGN D3.11).

## Notes for Phase 4
- The MCP server wraps the agent API (`/v1/payment-requests`, `/v1/payment-requests/{id}`, `/v1/limits`).
  `list_recent_payments` needs a new `GET /v1/payment-requests?limit=` endpoint.
- Payments now finish on their own (worker on by default in dev): a request goes authorized → executing →
  settled/failed within ~1–2 s on the simulated rail. MCP `get_payment_status` can just poll.
- Amounts ending in `13` paise fail on the simulated rail: handy for demoing a failed payment.

## Known environment issue (Hatim's laptop)
Windows Defender and Malwarebytes scan every Python file on import (10–30 s per `uv run`). Fix (Hatim,
needs admin): exclude `E:\Projects\agentpay-guard\backend\.venv` and `%LOCALAPPDATA%\uv`.
The Windows console can't print ₹ (cp1252): CLI output uses "Rs".
After the laptop sleeps, Docker Desktop's IPv6 (`::1`) port forwarding can break: dev URLs now use
`127.0.0.1` (2026-12-10). If `/health` says db/redis "down" but `docker ps` is healthy, also check for
**orphaned uvicorn processes** still holding port 8000 (killing only the reloader leaves its child alive):
`Get-CimInstance Win32_Process -Filter "Name='python.exe'" | ? CommandLine -match 'spawn_main'`.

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
- Confirm CI is green for the Phase 3 commit.
- "Start phase 4" when ready.
- Optional: antivirus exclusions; `winget install GitHub.cli` + `gh auth login` so Claude can watch CI.

## How to run
```
make up        # Postgres :5433 + Redis :6379 (Docker Desktop must be running)
make install   # uv sync
make migrate   # dev DB → 0004
make seed      # demo user + merchants + ₹1,000 (prints user_id and merchant ids)
make test
make dev       # http://localhost:8000/docs  (admin key: dev-admin-key-change-me)
make verify-chain
```
