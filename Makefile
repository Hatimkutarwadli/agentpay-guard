# Developer commands. Recipes are kept to plain `cd X && cmd` so they work the same
# from Git Bash, cmd.exe (GNU make on Windows) and Linux CI.

.PHONY: help install up down reset-db dev migrate seed test lint format verify-chain anchor bench eval-compiler ingest eval-explainer ui-install ui ui-test ui-demo top-up train-predictor prod-up prod-down prod-logs prod-seed demo-video

help:
	@echo "install   install Python deps (uv sync)"
	@echo "up        start Postgres + Redis (docker compose)"
	@echo "down      stop them"
	@echo "reset-db  stop them AND delete the Postgres volume"
	@echo "dev       run the API with auto-reload on :8000"
	@echo "migrate   apply Alembic migrations to the dev database"
	@echo "test      run the full test suite"
	@echo "lint      ruff lint + format check"
	@echo "format    auto-fix lint and formatting"
	@echo "seed          demo user + merchants + ₹1,000 wallet (dev DB, safe to re-run)"
	@echo "verify-chain  verify the ledger hash chain + exported anchors (dev DB)"
	@echo "anchor        anchor today's ledger head and export it"
	@echo "bench         ledger benchmark (uses and wipes the TEST database)"
	@echo "ui-install    npm ci for the dashboard (frontend/)"
	@echo "ui            dashboard dev server on :5173 (needs make dev running)"
	@echo "ui-demo       SPEC §3 demo clicked through the dashboard (needs make dev + make ui)"
	@echo "demo-video    record the ~2 min demo to docs/demo/ (needs make dev + make ui + Gemini key)"
	@echo "top-up        dev only: add another Rs 1,000 to the demo wallet"
	@echo "ui-test       dashboard type check + tests"
	@echo "eval-compiler run the 50-mandate Policy Compiler eval on Gemini (needs GEMINI_API_KEY)"
	@echo "ingest    chunk + embed backend/corpus into the dev DB (re-embeds only what changed)"
	@echo "eval-explainer run the 30-question Explainer eval on Gemini (needs make ingest first)"
	@echo "prod-up       production stack (Caddy + API + Postgres + Redis) from .env.prod"
	@echo "prod-seed     demo user + merchants + wallet in the production stack"
	@echo "prod-logs / prod-down   follow logs / stop the production stack"
	@echo "train-predictor train + measure the Approval Predictor on synthetic data (writes model_v1.json)"

install:
	cd backend && uv sync

up:
	docker compose up -d --wait

down:
	docker compose down

reset-db:
	docker compose down -v

dev:
	cd backend && uv run --env-file dev.env uvicorn app.main:app --reload --port 8000

migrate:
	cd backend && uv run alembic upgrade head

test:
	cd backend && uv run pytest

lint:
	cd backend && uv run ruff check . && uv run ruff format --check .

format:
	cd backend && uv run ruff check --fix . && uv run ruff format .

seed:
	cd backend && uv run python -m app.seed

verify-chain:
	cd backend && uv run python -m app.ledger.cli verify

anchor:
	cd backend && uv run python -m app.ledger.cli anchor

bench:
	cd backend && uv run python scripts/bench_ledger.py

eval-compiler:
	cd backend && uv run python -m app.compiler.eval_run

ingest:
	cd backend && uv run python -m app.explainer.ingest

eval-explainer:
	cd backend && uv run python -m app.explainer.eval_run

train-predictor:
	cd backend && uv run python -m app.predictor.train

ui-install:
	cd frontend && npm ci

ui:
	cd frontend && npm run dev

ui-test:
	cd frontend && npm run typecheck && npm test

ui-demo:
	cd frontend && npm run e2e

demo-video:
	cd frontend && npx playwright test -c playwright.video.config.ts

top-up:
	cd backend && uv run python -m app.seed --top-up

# --- Production / demo deployment (Phase 9). --env-file: compose would otherwise read the dev
# .env (which may hold a dev Gemini key) for ${...} values.
PROD = docker compose --env-file .env.prod -f docker-compose.prod.yml

prod-up:
	$(PROD) up -d --build --wait

prod-seed:
	$(PROD) exec api python -m app.seed

prod-logs:
	$(PROD) logs -f --tail 100

prod-down:
	$(PROD) down
