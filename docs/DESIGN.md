# Design Decisions

Each entry: **Decision → Alternatives considered → Why → Interview question this answers.**
Newest phase at the bottom. The interview-ready versions of these answers are in `INTERVIEW_PREP.md`.

---

## Phase 0 — Setup

### D0.1 Use `uv` to manage Python, the virtualenv and dependencies
- **Alternatives:** pip + venv + requirements.txt; Poetry.
- **Why:** one tool installs the exact Python version (3.12) and the packages. `uv.lock` pins every
  transitive dependency, so CI and every machine run identical versions (`uv sync --locked` fails if
  the lockfile is stale). It's also 10–100× faster than pip, which matters on every CI run.
- **Interview Q:** "How do you make sure your code runs the same on your laptop and in CI?"

### D0.2 Monorepo with `backend/` as its own Python project
- **Alternatives:** separate repos for backend, MCP server and frontend; Python project at the repo root.
- **Why:** one repo means one clone, one CI and one commit history for the demo. Keeping
  `pyproject.toml` inside `backend/` leaves room for `frontend/` (Node) and `mcp_server/` without
  mixing toolchains at the root.
- **Interview Q:** "How is your repo structured and why?"

### D0.3 App factory `create_app(settings)` with resources on `app.state`
- **Alternatives:** a global `engine = create_async_engine(...)` at import time; dependency overrides only.
- **Why:** each test builds an app with its own settings (test DB, or a deliberately broken Redis
  URL) without patching globals. The DB pool and Redis client are created in FastAPI's `lifespan`
  (startup) and closed on shutdown, so connections never leak.
- **Interview Q:** "How do you test the failure path when a dependency is down?"

### D0.4 `/health` checks Postgres and Redis and returns 503 if either is down
- **Alternatives:** always return `{"status":"ok"}` (a liveness check only).
- **Why:** "the process is running" isn't the same as "it can serve requests". A load balancer
  or orchestrator should stop routing to an instance that can't reach its database. Both checks run
  in parallel, each with a 2-second timeout, so a hanging dependency can't hang the health check.
  Checked manually: stopping Redis → 503; restarting it → 200 again without restarting the API.
- **Interview Q:** "What's the difference between liveness and readiness?"

### D0.5 Separate test database, created by an init script
- **Alternatives:** run tests on the dev DB; SQLite for tests.
- **Why:** tests can wipe data freely without destroying dev data. SQLite would hide
  Postgres-specific behaviour this project depends on (advisory locks, triggers, isolation levels),
  so tests use real Postgres 16, the same as production.
- **Interview Q:** "Why not use SQLite or mocks for your database tests?"

### D0.6 Migration test: upgrade → downgrade → upgrade, plus a single-head check
- **Alternatives:** trust migrations until they fail in deployment.
- **Why:** a broken `downgrade()` is only discovered when you urgently need to roll back. Running the
  full cycle in CI catches it early. The single-head check catches two migrations branching from the
  same parent.
- **Interview Q:** "How do you manage schema changes safely?"

### D0.7 Postgres on host port 5433; the `pgvector/pgvector:pg16` image from day one
- **Alternatives:** port 5432; plain `postgres:16`, switching images in Phase 7.
- **Why:** this machine already runs a local Postgres on 5432. Using 5433 avoids a confusing clash
  where the app connects to the wrong server. The pgvector image is plain Postgres 16 plus an
  extension that is *available but not enabled* until Phase 7, so there's no image switch later.
- **Interview Q:** "What problems did you hit setting up the dev environment?"

### D0.8 Database URL never stored in `alembic.ini`
- **Alternatives:** the default template hard-codes `sqlalchemy.url` in the ini file.
- **Why:** credentials stay out of git, and there is exactly one source of truth (`DATABASE_URL`
  through the app settings). The test suite injects the test-DB URL programmatically.
- **Interview Q:** "How do you handle configuration and secrets?"

### D0.9 `.gitattributes` forces LF line endings
- **Alternatives:** rely on each developer's `core.autocrlf` setting.
- **Why:** on Windows, git was about to check files out with CRLF. A CRLF shell script fails inside
  Linux containers and CI with confusing errors (`/bin/sh^M: bad interpreter`). Pinning LF in the
  repo makes behaviour identical on every machine.
- **Interview Q:** "Any cross-platform issues developing on Windows?"

---

## Spec review (2026-12-05) — changes folded into SPEC.md

### S1 Ledger holds to prevent overspending the budget
- **Problem:** two ₹200 requests arrive together. Both read "₹300 left", both are allowed, and ₹400
  is spent. Pending approvals didn't count against the budget either.
- **Alternatives:** a cached counter in Redis; a `SELECT ... FOR UPDATE` on a budget row; `SERIALIZABLE` isolation everywhere.
- **Decision:** every allowed or approved payment first posts a **hold** (wallet → wallet_held), inside
  one transaction under a per-agent lock. Settle turns the hold into spend; failure releases it.
  Budget usage = settled spend + active holds, read from the ledger.
- **Why:** the ledger stays the single source of truth, failed payments clean up naturally (Phase 3),
  and this is how real card networks work (authorize → capture / void).
- **Interview Q:** "How do you stop two concurrent requests from both spending the last ₹100?"

### S2 The hash chain covers postings, and anchors are published outside the DB
- **Problem:** hashing only the journal-entry row means a changed posting amount goes undetected.
  Also, anyone who can write to the DB can recompute the whole chain, or delete the newest rows.
- **Alternatives:** a Merkle tree; signing each entry with a private key.
- **Decision:** the canonical JSON includes the sorted postings. Daily anchors (last seq + hash) are
  exported to a separate git repo or gist that the DB admin can't silently rewrite.
- **Why:** a hash chain alone only detects edits made by someone who doesn't recompute the chain. An
  external anchor turns it into real tamper evidence. It's the same idea as Certificate Transparency logs.
- **Interview Q:** "If an attacker has DB access, can't they just recompute your hash chain?"

### S3 Gapless `seq`, assigned under the chain-head lock
- **Problem:** `BIGSERIAL` hands out numbers before commit. A rollback leaves gaps, and transaction A
  can get seq 5 but commit after B's seq 6, breaking the `prev_hash` order.
- **Decision:** take `pg_advisory_xact_lock(<ledger>)`, read the last `(seq, entry_hash)`, insert
  `seq + 1`. Ledger writes are serialized.
- **Why:** a chain has to be linear. Serializing writes costs throughput, but at demo scale that's
  fine, and the throughput is measured and reported in the README rather than hidden.
- **Interview Q:** "Doesn't a global lock kill your throughput?"

### S4 Idempotency at the ledger level; 409 on a payload mismatch
- **Decision:** `journal_entries.idempotency_key` is UNIQUE, with a `request_hash` beside it. A replay
  with the same payload returns the original result. A replay with a different payload returns 409.
- **Why:** Phase 1 has to prove "500 parallel duplicates → 1 posting" before `payment_requests`
  exists. Silently returning the old result for a *different* request would hide a client bug.
- **Interview Q:** "What happens if a client reuses an idempotency key with a different amount?"

### S5 Policy-engine semantics pinned down
Calendar periods (week starts Monday, in the policy's timezone). Time windows may cross midnight.
Precedence is block > needs_approval > allow. Going over `per_txn_max` → block. Category and verified
status come from the merchant record, never from the agent's text. One active policy per agent. The
engine runs again when the user approves. Redis down → block (fail closed). Amounts must be strict integers.
- **Why:** each of these was ambiguous, and leaving them open means the 30+ table-driven tests in
  Phase 2 would encode guesses. Calendar periods were chosen over rolling windows because users can
  read them; the boundary-gaming trade-off (spend late Sunday, again on Monday) is accepted and documented.
- **Interview Q:** "Walk me through how a payment request is evaluated."

### S6 AI components stay boundable
The Policy Compiler marks any value it **assumed** (e.g. the 06:00 end of "after midnight"). The RAG
explainer quotes retrieved text as data and has no tools. The Approval Predictor never overrides a
block, is opt-in and capped, and its synthetic-data metrics are labelled as such.
- **Why:** this keeps CLAUDE.md rule 1 (the LLM never decides whether money moves) and rule 5
  (untrusted text is never treated as instructions) defensible.
- **Interview Q:** "Isn't auto-approval by a model just letting AI move money?"
