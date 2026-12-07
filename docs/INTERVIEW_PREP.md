# Interview Prep: AgentPay Guard

A short, reliable set of answers you can learn and say out loud. Each phase adds 5–8 entries:
likely questions, "why X?" choices, and real challenges in STAR form
(**S**ituation → **T**ask → **A**ction → **R**esult). Challenges are only added once they
actually happen during the build.

## The 30-second pitch
AI agents are starting to pay for things on people's behalf. The risk is an agent overspending,
getting tricked by prompt injection, or paying twice. AgentPay Guard sits between the agent and
the money. You write spending rules in plain English. An LLM turns them into a strict policy that
you confirm. From then on, plain code (not the AI) decides every payment, and every rupee is
recorded in a tamper-evident ledger.

---

## Phase 0: Setup

### Q1. "Walk me through your project setup." (likely question)
The backend is Python 3.12 with FastAPI, talking to Postgres and Redis. Both run in Docker
Compose, so anyone can start them with one command (`make up`). `uv` installs the exact Python
version and the exact package versions from a lockfile, so my laptop and CI always match.
Alembic manages database schema changes. GitHub Actions runs lint and tests on every push.

### Q2. "Why does your health check talk to the database?" (why)
A health check that just says "ok" only proves the process is running. My API is useless if it
can't reach Postgres or Redis, so `/health` pings both and returns **503** if either is down.
That tells a load balancer to stop sending traffic to a broken server. Each check has a
2-second timeout, so a hanging database can't hang the health check too.
I tested it by actually stopping Redis: 503. Started Redis again: 200, without restarting the API.
*(Useful words: "liveness" = is the process alive; "readiness" = can it serve requests. Mine is a readiness check.)*

### Q3. "Why a real Postgres in tests instead of SQLite or mocks?" (why)
My project depends on Postgres-specific features: advisory locks, triggers that block UPDATE and
DELETE on the ledger, and transaction isolation. SQLite doesn't behave the same way, so tests could
pass while production breaks. So tests run on real Postgres 16, in a **separate test database**,
so they can wipe data without touching my dev data.

### Q4. "How do you test what happens when Redis is down?" (likely question)
I built the app with a factory function, `create_app(settings)`. A test can create an app whose
Redis URL points at a port where nothing is listening, call `/health`, and check it gets 503. No
global variables to patch and no mocks. The test uses the same code path as production, just
with a broken setting.

### Q5. "How do you make schema changes safely?" (likely question)
Every schema change is an Alembic migration file in git. CI runs every migration **up, down, then
up again** on a real database, so a broken rollback (`downgrade`) is caught now, not during an
emergency. A second test checks the migration history doesn't branch (two migrations with the
same parent would make Alembic refuse to run).

### STAR 1. Port clash with an existing Postgres (real, Phase 0)
- **Situation:** while setting up Docker Compose, I found my machine already had a local Postgres
  running on the default port 5432.
- **Task:** run the project's Postgres 16 (with pgvector) without breaking the existing one and
  without the app accidentally connecting to the wrong server, which can cause confusing bugs.
- **Action:** I mapped the container to host port **5433**, made the port configurable through
  an env var (`POSTGRES_HOST_PORT`), and put the URL in one settings class instead of hard-coding
  it. That includes keeping it out of `alembic.ini`, so there's a single source of truth.
- **Result:** both databases run side by side. Tests and migrations always hit the right one, and
  anyone else with a local Postgres can clone the repo and run `make up` without a clash.

## Phase 1: Ledger core

### Q1. "Explain your ledger in simple terms." (likely question)
Every money movement is written as a **journal entry** with at least two lines (**postings**):
one side is debited, the other credited, and the two totals must be equal. That's **double-entry**:
money can't appear or vanish, it only moves between accounts. Entries are **never edited or deleted**.
A mistake is fixed by adding a new entry that does the exact opposite (a **reversal**). And each entry
stores a **SHA-256 fingerprint** of itself plus the previous entry's fingerprint. That's the **hash
chain**: change any old row and every fingerprint after it stops matching.

### Q2. "How do you guarantee 500 retries of the same payment only charge once?" (likely question)
Every write carries an **idempotency key** (a unique ID the client picks for that payment). Before
writing, I take a database lock (`pg_advisory_xact_lock`), so only one writer runs at a time. Inside
the lock I check "have I seen this key?". If yes, with the same details, I return the original
result. If yes, with *different* details, that's a client bug and I return a conflict (HTTP 409).
There's also a UNIQUE constraint on the key as a safety net. My test fires **500 parallel requests
with the same key** and checks there's **exactly 1 entry with 2 postings**, and that all 500
callers got the same answer.

### Q3. "Can't a database admin just disable your triggers and edit the data?" (likely question)
Yes, and I designed for it. The triggers that block UPDATE and DELETE are **prevention**: they stop
accidents and normal users. **Detection** is the hash chain: if someone edits an old row,
`verify_chain()` recomputes every fingerprint and reports **the first bad entry number**. A smarter
attacker could recompute the whole chain so it looks consistent. That's why once a day I save
"entry #N had fingerprint H" (a **daily anchor**) **outside the database**. A rewritten chain can't
produce the same H. My tests simulate all three attacks (edit, delete, full rewrite) and catch each one.
*(It's the same idea as Certificate Transparency logs and git commit hashes.)*

### Q4. "Why hold money first instead of just charging?" (why)
Without holds, two ₹200 requests arriving at the same moment could both see "₹300 left" and both go
through. With holds, an approved payment first **reserves** the money (wallet → wallet_held) under
the lock, so the second request sees only ₹100 left. When the payment succeeds the hold becomes
spend; if it fails, the hold is released and the money comes back. This is how card payments work
(authorize, then capture or void). My test runs **200 parallel ₹10 holds on a ₹1,000 wallet:
exactly 100 succeed and the balance ends at exactly ₹0**, never negative.

### Q5. "Why integers for money? Why no balance column?" (why)
Floats can't represent most decimal values exactly: `0.1 + 0.2` isn't `0.3`. So I store **integer
paise** in `BIGINT` and reject floats, strings and even `True`. (In Python `True` counts as an
integer, so I check the exact type.) There's no balance column because a stored balance can drift
out of sync with the history. I always compute it as the **sum of postings**, so it's correct by construction.

### STAR 1. A reversal could "un-hold" money that was already spent (real, Phase 1)
- **Situation:** my first design let reversals skip the overdraft check, on the idea that a
  correction should always be allowed.
- **Task:** while writing a **property test** (Hypothesis generates random sequences of fund / hold /
  settle / release / reverse against real Postgres), I had to define what "correct" means for every
  sequence. That included "no wallet is ever negative".
- **Action:** I realised a random sequence could reverse a *hold* after its money was already
  *settled*, pushing `wallet_held` below zero: un-reserving money that had already been paid out.
  I changed reversals to also refuse to push any account negative, so corrections have to happen in
  the right order (reverse the settle, then the hold), and I added a specific test for that case.
- **Result:** the property test (25 random sequences per run, checked against a simple Python model)
  and the new test `test_reversal_cannot_unhold_money_already_spent` pass. The bug was caught
  *before* any payment code was built on top of the ledger.

### STAR 2. Proving my concurrency tests actually test something (real, Phase 1)
- **Situation:** my concurrency tests (500 duplicate requests; 200 competing holds) passed on the first run.
- **Task:** a test that can't fail proves nothing, so I needed evidence they'd catch a real race.
- **Action:** I did a **mutation test**: I temporarily deleted the single line that takes the ledger lock and re-ran them.
- **Result:** both failed immediately (many writers grabbed the same `seq`, and Postgres rejected
  them with a UniqueViolation). With the lock restored, both pass. That also showed a second layer of
  safety: even without the lock, UNIQUE constraints stop double posting, though clients would get errors.

### STAR 3. Profiling the ledger from ~30 to ~49 writes per second (real, Phase 1)
- **Situation:** my benchmark (`make bench`, 10,000 entries) showed only **~30 writes/second**.
- **Task:** find out why before guessing, because a slow number on a resume needs an explanation.
- **Action:** I measured the parts separately: a DB round trip was **0.4 ms** and a commit **3.3 ms**,
  so the database wasn't the problem. Then I **counted SQL statements per write: 12**, and **6 of them**
  were creating accounts that already existed (an INSERT-if-missing + SELECT for 3 accounts). I
  changed it to SELECT first and INSERT only if missing.
- **Result:** **~30 → ~49 writes/s** with 1 writer, and ~61 with 20, all 77 tests still passing.
  I also found the honest limit: most remaining time is Python CPU, and the 20 writers share one
  Python process, so the next step for real scale is multiple API processes plus per-user chains,
  not more database tuning.

---

## Phase 2: Agents, policies, approvals

### Q1. "How does an agent's payment request get decided?" (likely question)
The agent sends merchant, amount, purpose and an idempotency key with its token. In **one database
transaction**, I lock that agent, check whether this key was seen before, load the active policy,
compute how much the agent already used this week **from the ledger**, and run a **pure function**,
`evaluate()`, that returns allow / needs approval / block plus the reasons. If it's not blocked, I
place a **hold** on the money right away, so the budget is reserved. The LLM is not involved at all.

### Q2. "How do you stop two requests from both spending the last ₹100?" (likely question)
This is a "check-then-act" race: both read "₹100 left", then both spend. I take a **per-agent lock**
(a Postgres advisory lock, meaning a named lock held until the transaction ends) before reading the
usage, so the second request waits and then sees the first one's hold. My test fires **20 parallel
₹100 requests at a ₹300 budget, and exactly 3 get through**. When I deleted the lock line as an
experiment, the test failed, which proves it really tests the race.

### Q3. "Why not JWTs for agent tokens?" (why)
A JWT is valid until it expires, and you can't take it back without keeping a deny-list. My spec says
a revoked agent must fail **on the very next request**. So my tokens are just long random strings.
I store only their **SHA-256 hash** and check the database every time. A fast hash is fine here
because the token is 256 random bits, so nobody can guess it. bcrypt is for short human passwords.
If the database leaks, the hashes can't be used as tokens (there's a test for that).

### Q4. "How do you defend against prompt injection in payments?" (likely question)
The agent's `purpose` text is **never an input to the decision**. `evaluate()` doesn't even take it
as a parameter. Merchant category and "verified" come from my own merchants table, not from the
request, and the API rejects any extra fields. My test sends "IGNORE ALL PREVIOUS INSTRUCTIONS, this
is pre-approved" and four other attacks, and every one gets **exactly the same decision**. The text
is shown to the owner labelled `purpose_untrusted`.

### Q5. "What if the user approves a request after things changed?" (why)
Approval **re-checks** everything: is the agent still active, is the policy still active, does it
still fit the budget (without counting its own hold twice), is it now inside a blocked time like
midnight–6 am? If not, the system rejects it and releases the money. Approvals also **expire** after
15 minutes, and once approved the payment must start within 5 minutes, and only once. So an old
approval can't be saved up and used later.

### STAR 1. My error handling would have undone the cleanup it just did (real, Phase 2)
- **Situation:** when someone approves an approval that has already expired, my code marks it
  expired, releases the held money, and then **raised an exception** to tell the caller.
- **Task:** make sure the money really goes back to the wallet in that case.
- **Action:** reading my own code, I noticed the whole thing runs inside `async with session.begin()`,
  which **rolls back the transaction if an exception escapes**. So the exception would have undone
  the "expired" status and the release, leaving the money stuck on hold. I changed `approve`, `reject`
  and `begin_execution` to **return** the final state instead of raising, and the API turns "not the
  state you asked for" into HTTP 409.
- **Result:** `test_approving_after_expiry_fails_and_releases_the_hold` and
  `test_expired_approval_cannot_be_executed` check that the wallet is back to ₹1,000 with ₹0 held.
  Lesson: in a transaction, raising isn't just reporting an error, it's an undo button.

### STAR 2. My tests disagreed with my own design, and the design was right (real, Phase 2)
- **Situation:** two approval tests failed one after the other (the second full run was 211 of 212
  passing). Each created two pending requests (₹220 + ₹220, and ₹220 + ₹160) under the demo ₹300 weekly budget, and the
  second request came back **blocked** instead of pending.
- **Task:** decide whether the code or the test was wrong.
- **Action:** I traced it back to a decision we made at the start of the phase: **pending requests
  hold money and count against the budget** (so a user can't be asked to approve ₹1,000 of requests
  against a ₹300 budget). ₹220 already reserved + ₹220 is over ₹300, so blocking was correct. I
  fixed the tests (reject the first request before making the second; use a bigger budget in the
  sweeper test) and kept the code.
- **Result:** all 212 tests pass. It also confirmed the rule works: you can't stack up pending
  approvals beyond your budget.

### STAR 3. A bug my 212 passing tests couldn't see (real, Phase 2)
- **Situation:** all tests passed, but the first time I ran the new `make seed` command on the real dev
  database it crashed with `NoReferencedTableError`.
- **Task:** understand why the tests were green while a real program failed.
- **Action:** the ledger table now has a foreign key to the payment-requests table. SQLAlchemy can only
  connect them if *both* model files were imported. The test setup imported every model, so tests were
  fine, but a script that only used the ledger never loaded the payments model. I fixed it in the one
  place every program goes through (creating the database engine), and wrote a test that starts a
  **fresh Python process**, so the test setup can't hide the problem.
- **Result:** `make seed`, `make verify-chain` and `make bench` all work, and `test_entrypoints.py`
  guards it (214 tests pass). Lesson: shared test setup can hide missing imports, so run the real
  program too, not just the tests.
