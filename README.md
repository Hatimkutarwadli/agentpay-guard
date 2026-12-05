# AgentPay Guard

A guardrail and payment layer for AI agents. Agents can pay on your behalf through an MCP tool,
but only inside plain-English spending mandates you set. Every payment is recorded in a
tamper-evident double-entry ledger, and you can revoke an agent's access at any time.

> **Status:** Phase 0 (project setup) complete. See [`docs/SPEC.md`](docs/SPEC.md) for the full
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
```

## Tech stack
Python 3.12 · FastAPI · SQLAlchemy 2 (async) · Alembic · PostgreSQL 16 + pgvector · Redis ·
pytest · Docker Compose · GitHub Actions
