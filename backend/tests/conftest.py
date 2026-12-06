"""Shared test fixtures.

Tests never touch the dev database: they use TEST_DATABASE_URL (a separate database) and
TEST_REDIS_URL (a separate Redis DB number). Both default to the docker compose setup.
"""

import os
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from hypothesis import settings as hypothesis_settings
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, AsyncSession, async_sessionmaker

from app.config import Settings
from app.db import make_engine, make_sessionmaker
from app.ledger.models import User
from app.main import create_app

TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL", "postgresql+asyncpg://agentpay:agentpay@localhost:5433/agentpay_test"
)
TEST_REDIS_URL = os.environ.get("TEST_REDIS_URL", "redis://localhost:6379/1")

BACKEND_DIR = Path(__file__).resolve().parent.parent

# Hypothesis fails any example slower than 200 ms by default. On a busy laptop (antivirus
# scanning, other apps) that makes tests flaky for reasons unrelated to correctness, so the
# per-example deadline is off. Correctness checks are unaffected.
hypothesis_settings.register_profile("agentpay", deadline=None)
hypothesis_settings.load_profile("agentpay")
LEDGER_TABLES = "users, accounts, journal_entries, postings, daily_anchors"


def alembic_config() -> Config:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    cfg.set_main_option("sqlalchemy.url", TEST_DATABASE_URL)
    cfg.attributes["configure_logger"] = False
    return cfg


# --- HTTP app -----------------------------------------------------------------------------


@pytest.fixture
def settings() -> Settings:
    return Settings(app_env="test", database_url=TEST_DATABASE_URL, redis_url=TEST_REDIS_URL)


@pytest.fixture
def make_client():
    """Build an HTTP client for an app created with the given settings.

    `ASGITransport` calls the app in-process (no real server or port), and
    `app.router.lifespan_context` runs the app's startup/shutdown so the DB engine and
    Redis client exist exactly as they would in production.
    """

    async def _make(app_settings: Settings) -> tuple[FastAPI, httpx.AsyncClient]:
        app = create_app(app_settings)
        return app, httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        )

    return _make


@pytest.fixture
async def client(settings, make_client) -> AsyncIterator[httpx.AsyncClient]:
    app, http = await make_client(settings)
    async with app.router.lifespan_context(app), http:
        yield http


# --- Database -----------------------------------------------------------------------------


@pytest.fixture(scope="session")
def migrated_db() -> None:
    """Bring the test database to the latest schema once per test session."""
    command.upgrade(alembic_config(), "head")


async def bypass_triggers(conn: AsyncConnection) -> None:
    """Disable all triggers for this connection's session.

    `session_replication_role = replica` is meant for replication tools, and it needs a
    superuser. Tests use it for two things only: wiping the append-only tables between
    tests, and simulating an attacker with DB-admin rights in the tampering tests.
    """
    await conn.execute(text("SET session_replication_role = replica"))


async def reset_ledger(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        await bypass_triggers(conn)
        await conn.execute(text(f"TRUNCATE {LEDGER_TABLES} RESTART IDENTITY CASCADE"))
        await conn.execute(text("SET session_replication_role = origin"))


@pytest.fixture
async def db_engine(migrated_db) -> AsyncIterator[AsyncEngine]:
    # Up to 50 connections: enough for real contention in the concurrency tests, and well
    # under Postgres' default max_connections (100).
    engine = make_engine(TEST_DATABASE_URL, pool_size=20, max_overflow=30)
    await reset_ledger(engine)
    yield engine
    await engine.dispose()


@pytest.fixture
def sessionmaker(db_engine) -> async_sessionmaker[AsyncSession]:
    return make_sessionmaker(db_engine)


async def create_user(sm: async_sessionmaker[AsyncSession], name: str = "hatim") -> int:
    async with sm() as s, s.begin():
        user = User(name=name)
        s.add(user)
        await s.flush()
        return user.id


@pytest.fixture
async def user_id(sessionmaker) -> int:
    return await create_user(sessionmaker)
