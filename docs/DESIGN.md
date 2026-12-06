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

---

## Phase 1 — Ledger core

### D1.1 Two layers of safety: the database enforces the rules, Python validates first
- **Decision:** Python validates every entry (balanced, strict-int amounts > 0, at least 2 postings)
  before taking the lock. Postgres enforces the same rules again: a `CHECK (amount_paise > 0)`, and a
  **deferred constraint trigger** that rejects an unbalanced entry, or one with fewer than 2 postings, at COMMIT.
- **Alternatives:** Python only (simpler); DB only (worse error messages, wasted lock time).
- **Why:** Python gives clear errors and fails fast. The DB is the last line of defence against a
  future bug or a hand-typed SQL fix. The trigger is *deferred* because an entry and its postings are
  separate INSERTs: mid-transaction the entry is legitimately incomplete, and only the final state matters.
- **Proof:** `test_ledger_db_guards.py` inserts unbalanced, single-posting and empty entries with raw
  SQL, bypassing Python. All are rejected at commit.
- **Interview Q:** "What stops a bug in your code from writing an unbalanced entry?"

### D1.2 Append-only through triggers; detection through the hash chain
- **Decision:** `BEFORE UPDATE/DELETE` row triggers and a `BEFORE TRUNCATE` statement trigger on
  accounts, journal_entries, postings and daily_anchors.
- **Alternatives:** a separate DB role with only INSERT/SELECT grants; nothing (trust the app).
- **Why:** triggers protect against accidents and against anyone except a superuser. A superuser can
  disable triggers, and the tests do exactly that (`session_replication_role = replica`) to simulate
  an attacker. So triggers are *prevention* and the hash chain plus anchors are *detection*. A
  restricted role is good extra hardening for deployment (Phase 9), but it doesn't remove the need
  for detection either.
- **Interview Q:** "Can't a DBA just disable your triggers?" → Yes. That's why the chain and anchors exist.

### D1.3 Accounts are append-only too
- **Why:** postings reference `account_id`, and the hash covers `account_id`. If accounts could be
  edited, an attacker could rename `wallet` ↔ `attacker` without touching a single hashed row.
  Making accounts immutable closes that gap.
- **Interview Q:** "What isn't covered by your hash chain?"

### D1.4 One global ledger lock (`pg_advisory_xact_lock`), held until COMMIT
- **Decision:** every write takes one transaction-scoped advisory lock, then does the idempotency
  check, the overdraft check, reads the chain head and inserts `seq + 1`.
- **Alternatives:** `SERIALIZABLE` isolation with retries; `SELECT ... FOR UPDATE` on a chain-head row;
  per-user chains with per-user locks.
- **Why:** a chain is linear by definition, so writes must be ordered. The lock makes the idempotency
  check and the overdraft check race-free *for free*: inside the lock, "check then insert" can't be
  interleaved. It's transaction-scoped, so a crash or rollback releases it automatically.
- **Proof (mutation test):** with the lock removed, both concurrency tests fail (duplicate `seq` →
  UniqueViolation). With the lock, `500 parallel duplicates → exactly 1 entry, 2 postings`, and
  `200 parallel ₹10 holds on a ₹1,000 wallet → exactly 100 succeed, balance 0, seq 1..101 with no gaps`.
- **Cost / how it would scale:** throughput is bounded by how long the lock is held. The upgrade path
  is per-user chains (one lock per user, so users stop competing) and anchoring each chain's head.
  Not needed at demo scale; documented as a known limit.
- **Interview Q:** "Doesn't a global lock kill your throughput?"

### D1.5 Idempotency: check under the lock, UNIQUE constraint as a backstop, request_hash for conflicts
- **Why:** under the lock, a duplicate either already committed (we see it and return the original)
  or hasn't started. The UNIQUE constraint on `idempotency_key` catches anything if the lock were
  ever bypassed. `request_hash` (a fingerprint of kind + postings) separates an honest retry (same
  payload → same answer, `replayed=True`) from a client bug (same key, different amount →
  `IdempotencyConflict`, HTTP 409 later).
- **Interview Q:** "How do you make payments idempotent under concurrency?"

### D1.6 The hash covers the postings (sorted), the timestamp is set by Python
- **Decision:** `entry_hash = sha256(prev_hash + canonical_json({seq, kind, idempotency_key,
  created_at, reverses_entry_id, postings sorted by (account, direction, amount)}))`.
- **Why:** sorted postings and sorted JSON keys mean the same entry always gives the same bytes.
  `created_at` is set by the application in UTC with microsecond precision, exactly what `timestamptz`
  stores, so the value hashed is the value read back (a DB `DEFAULT now()` would be unknown at hash time).
- **Proof:** unit tests show the hash changes if *any* field changes (even 1 paisa or 1 microsecond)
  and doesn't change for reordered postings or the same instant written in another timezone.
- **Interview Q:** "How do you make hashing deterministic?"

### D1.7 Overdraft checks under the lock; reversals must respect them too
- **Decision:** `hold` can't push `wallet` below 0; `settle`/`release` can't push `wallet_held` below 0.
  A reversal can't push *any* account in the entry below 0.
- **Why (found while writing the DB property test):** the first version let reversals skip the check
  ("a correction must always be possible"). But reversing a *hold* whose money was already *settled*
  would make `wallet_held` negative, i.e. un-hold money that's already spent. The correct fix is to
  reverse in order (settle first, then hold). `test_reversal_cannot_unhold_money_already_spent` covers it.
- **Interview Q:** "How do you correct a mistake in an append-only ledger?"

### D1.8 No balance column, ever
- **Why:** a stored balance can drift from the postings that produced it. Computing `SUM(postings)`
  makes that impossible. At this scale the SUM is cheap (indexed by account_id). At large scale you'd
  add snapshot rows that are themselves verified against the postings, never a mutable counter.
- **Interview Q:** "Why not store the balance on the account row?"

### D1.9 `post_entry` runs in the caller's transaction and doesn't commit
- **Why:** Phase 3 must do "hold the money + mark the payment as executing" atomically. If the
  ledger committed on its own, a crash between the two steps would leave money held for a payment
  nobody knows about. The caller owns the transaction, and `test_failed_transaction_leaves_no_trace`
  proves a rollback leaves no entry and no seq gap.
- **Interview Q:** "How do you keep the ledger and the payment state consistent?"

### D1.10 Testing strategy: pure property tests plus a smaller DB property test
- **Decision:** a fast in-memory Hypothesis test (hundreds of random entry lists; the validator accepts
  exactly the balanced ones and the books always sum to 0), plus a slower DB test (25 random sequences
  of fund/hold/settle/release/reverse/invalid against real Postgres, compared with a simple Python model).
- **Why:** the pure test explores widely and cheaply. The DB test proves the SQL, triggers and service
  agree with the rules. Hypothesis' per-example `deadline` is off because this laptop's antivirus makes
  timing noisy. That affects speed, not correctness.
- **Interview Q:** "What is property-based testing and why use it for a ledger?"

### D1.11 `tzdata` dependency on Windows
- **Why:** `ZoneInfo("Asia/Kolkata")` raised `ZoneInfoNotFoundError` on Windows, which has no IANA
  timezone database. `tzdata` provides it. It's a conditional dependency (`sys_platform == 'win32'`),
  because Linux has the database built in.
- **Interview Q:** "Any cross-platform issues?"

### D1.12 Benchmark findings (and what they do and don't mean)
- **Measured** (`make bench`, Linux container on this laptop, 10,000 entries): ~49 writes/s with
  1 writer, ~61 with 20 concurrent writers; `verify_chain` over 10,000 entries in ~1–2.4 s
  (~4,000–9,500 entries/s; run-to-run noise on this laptop is large).
- **Found by profiling:** the first run gave ~30 writes/s. Counting SQL showed 12 statements per write,
  6 of them `get_or_create_account` (an INSERT ... ON CONFLICT + SELECT for 3 accounts). Switching to
  SELECT-first (INSERT only if missing) gave ~49/s.
- **Honest caveats:** each write's DB time is only ~5–11 ms (round trip 0.4 ms, commit 3.3 ms). Most of
  the rest is Python CPU, and all 20 "concurrent" writers share one Python process and one CPU thread,
  so this benchmark is CPU-bound before it's lock-bound. Raw Python on this laptop is also slow (a
  plain loop is ~4× slower on Windows than in the container). Fine for a demo, and the path to more
  throughput is known (D1.4: per-user chains, multiple API processes).
- **Interview Q:** "How fast is your ledger, and what limits it?"
