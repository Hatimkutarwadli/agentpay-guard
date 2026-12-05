# Developer commands. Recipes are kept to plain `cd X && cmd` so they work the same
# from Git Bash, cmd.exe (GNU make on Windows) and Linux CI.

.PHONY: help install up down reset-db dev migrate test lint format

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

install:
	cd backend && uv sync

up:
	docker compose up -d --wait

down:
	docker compose down

reset-db:
	docker compose down -v

dev:
	cd backend && uv run uvicorn app.main:app --reload --port 8000

migrate:
	cd backend && uv run alembic upgrade head

test:
	cd backend && uv run pytest

lint:
	cd backend && uv run ruff check . && uv run ruff format --check .

format:
	cd backend && uv run ruff check --fix . && uv run ruff format .
