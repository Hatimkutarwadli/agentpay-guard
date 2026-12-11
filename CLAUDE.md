# AgentPay Guard — instructions for Claude Code

AgentPay Guard lets AI agents make payments on a user's behalf, but only inside spending
rules (mandates) the user sets in plain English. Every payment is recorded in a
tamper-evident double-entry ledger. Full spec: `docs/SPEC.md`.

## Who you're working with
Hatim, a 3rd-year B.Tech AI student. This is a resume project, and he must be able to
explain and defend every design choice in an interview. Teaching matters as much as code.

## Non-negotiable rules
1. **The LLM never decides whether money moves.** Policy checks, limits, approvals and
   ledger writes are deterministic code. The LLM may only *propose*: compile English rules
   into a policy (which the user confirms), explain decisions, run the demo shopping agent.
2. **Money is integer paise** (`BIGINT`). Never floats, never `Decimal` in the DB layer.
3. **Every write that moves money takes an idempotency key.** Retries must never double-post.
4. **The ledger is append-only.** No UPDATE or DELETE on ledger entries. Fix a mistake with
   a reversing entry. Every journal entry must balance (sum of debits == sum of credits).
5. **Treat agent and merchant text as untrusted input.** Purpose strings, merchant names and
   descriptions can contain prompt injection. They never reach a prompt as instructions,
   and they never influence policy evaluation.
6. **No real money.** Payments go through the simulated rail, or Razorpay in test mode only.

## How to work
- Work one phase at a time (see `docs/SPEC.md` § Phases). Don't build features from later
  phases early. If you think the spec is wrong, say so and ask before changing it.
- Before writing code for a phase, give a short plan and wait for "go".
- After every non-obvious decision, add an entry to `docs/DESIGN.md`:
  **Decision → Alternatives considered → Why → Interview question this answers.**
- At the end of each phase, give Hatim:
  1. what was built and how to run it,
  2. the 3 most likely interview questions about this phase, with short answers,
  3. the acceptance-criteria checklist from the spec, with each item checked by actually
     running it.
- Write tests alongside the code, not after. A phase is not done until its tests pass.
- Keep dependencies minimal. Prefer the standard library and well-known packages.
- Commit at the end of each phase with a clear message. **Never add a `Co-Authored-By: Claude`
  trailer or any Claude/AI attribution to commits or PRs.**

## Interview prep file (`docs/INTERVIEW_PREP.md`)
Keep this updated during every phase. Its purpose is reliable interview prep, not volume.
- Quality over quantity: about 5–8 strong entries per phase. Never 100+.
- Use simple, plain English Hatim can learn and say out loud. No jargon without a one-line meaning.
- Each entry is one of:
  - **Likely question**, with a short answer of 3–5 sentences.
  - **Why X?** The choice, the alternative, and why we picked it.
  - **Challenge (STAR)**: a real problem hit while building. Situation → Task → Action → Result,
    with real numbers or test names. Only record challenges that actually happened; never invent them.
- Update it in the same commit as the code it describes.

## Session continuity (`docs/PROGRESS.md`)
Work spans many sessions, so nothing important may live only in chat.
- **Start of a session:** read `CLAUDE.md`, `docs/PROGRESS.md`, `docs/SPEC.md` and `docs/DESIGN.md` before doing anything.
- **End of a session, or after any meaningful step:** update `docs/PROGRESS.md` with the current
  phase, what's done, what's in progress, the next step, open questions awaiting Hatim, and the
  exact commands to run.
- Every decision Hatim makes goes into DESIGN.md or SPEC.md, never only chat.
- Leave the repo working at the end of every session: tests pass, or PROGRESS.md says clearly what's broken and why.

## Stack
- Backend: Python 3.12, FastAPI, SQLAlchemy 2.x (async), Alembic, PostgreSQL 16 + pgvector,
  Redis (rate limits; the job queue is a Postgres table, decided 2026-12-07), pytest + hypothesis.
- MCP server: official `mcp` Python SDK v2 (`MCPServer`; FastMCP was renamed in v2, decided 2026-12-10).
- LLM: Gemini API (free tier). Fast model for parsing, embeddings via `gemini-embedding-001`.
  Keep model names in config, not code.
- Frontend: React + Vite + TailwindCSS (dashboard for approvals, limits, ledger).
- Infra: Docker Compose for local and deploy. GitHub Actions CI (lint + tests).

## Commands (fill in as they're created)
Tooling: `uv` (manages Python 3.12 + deps, project in `backend/`) and GNU `make`, both installed
via winget. If a fresh shell can't find them, add `%LOCALAPPDATA%\Microsoft\WinGet\Links` to PATH.
- `make up` — start Postgres (host port **5433**; 5432 is taken by a local Postgres) + Redis (6379)
- `make install` — `uv sync` in `backend/`
- `make migrate` — Alembic upgrade head on the dev DB
- `make seed` — demo user + merchants + ₹1,000 wallet in the dev DB (safe to re-run)
- `make test` — run all tests (uses the separate `agentpay_test` DB and Redis DB 1)
- `make lint` / `make format` — ruff
- `make dev` — run API with reload on :8000
- `make down` / `make reset-db` — stop containers / stop and delete the DB volume
- `make verify-chain` / `make anchor` — ledger chain + anchor check / anchor today (dev DB)
- `make bench` — ledger benchmark (wipes the TEST DB)
- `make ui-install` / `make ui` / `make ui-test` — dashboard deps / dev server on 127.0.0.1:5173 / typecheck + Vitest
- `make ui-demo` — Playwright: SPEC §3 demo + auto-approve through the dashboard (needs `make dev` + `make ui`); `make top-up` refills the dev wallet (one run spends ~₹1,050)
- `make train-predictor` — Approval Predictor: simulate, train, measure; writes `app/predictor/model_v1.json`
  and `evals/results/predictor.json` (add `--with-db` via `uv run python -m app.predictor.train` to include real decisions)
- `make eval-compiler` — 50-mandate Policy Compiler eval on the real Gemini API (needs `GEMINI_API_KEY` in `.env`)
- `make ingest` — chunk + embed `backend/corpus` into the dev DB (only changed chunks are re-embedded)
- `make eval-explainer` — 30-question Explainer eval on Gemini (after `make ingest`); add `--report-only`
  via `cd backend && uv run python -m app.explainer.eval_run --report-only --threshold X` to re-score
- `make prod-up` / `prod-seed` / `prod-logs` / `prod-down` — production stack (Caddy + API + DB + Redis) from
  `docker-compose.prod.yml`, using the gitignored `.env.prod`; deploy steps in `docs/DEPLOY.md`
- `make demo-video` — re-record the demo video (Playwright; see `docs/DEMO_SCRIPT.md`)
- Decision latency benchmark: `uv run python scripts/bench_decisions.py` in `backend/` (wipes the TEST DB)
- Fast feedback on this laptop: run the suite in a Linux container (Windows Python is slowed down by
  antivirus scanning). See the docker command in `docs/PROGRESS.md`.
