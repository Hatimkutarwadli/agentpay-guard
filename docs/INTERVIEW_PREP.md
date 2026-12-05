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
