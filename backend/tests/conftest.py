"""Shared test fixtures.

Tests never touch the dev database: they use TEST_DATABASE_URL (a separate database) and
TEST_REDIS_URL (a separate Redis DB number). Both default to the docker compose setup.
"""

import os
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import pytest
from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from hypothesis import settings as hypothesis_settings
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, AsyncSession, async_sessionmaker

import app.models  # noqa: F401
from app.config import Settings
from app.db import make_engine, make_sessionmaker
from app.ledger.models import User
from app.main import create_app

TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL", "postgresql+asyncpg://agentpay:agentpay@127.0.0.1:5433/agentpay_test"
)
TEST_REDIS_URL = os.environ.get("TEST_REDIS_URL", "redis://127.0.0.1:6379/1")
SIM_SECRET = "test-sim-webhook-secret"

BACKEND_DIR = Path(__file__).resolve().parent.parent

# Hypothesis fails any example slower than 200 ms by default. On a busy laptop (antivirus
# scanning, other apps) that makes tests flaky for reasons unrelated to correctness, so the
# per-example deadline is off. Correctness checks are unaffected.
hypothesis_settings.register_profile("agentpay", deadline=None)
hypothesis_settings.load_profile("agentpay")
LEDGER_TABLES = (
    "users, accounts, journal_entries, postings, daily_anchors, "
    "merchants, agents, policies, payment_requests, approvals, payment_attempts, webhook_events"
)


def alembic_config() -> Config:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    cfg.set_main_option("sqlalchemy.url", TEST_DATABASE_URL)
    cfg.attributes["configure_logger"] = False
    return cfg


# --- HTTP app -----------------------------------------------------------------------------


@pytest.fixture
def settings() -> Settings:
    # No background worker in tests: they run each step (execute, deliver webhook, reconcile)
    # explicitly, so every ordering and failure can be produced on purpose.
    return Settings(
        app_env="test",
        database_url=TEST_DATABASE_URL,
        redis_url=TEST_REDIS_URL,
        worker_enabled=False,
        payment_rail="simulated",
        sim_webhook_secret=SIM_SECRET,
        # Tests never call the real Gemini API, even if .env has a key: they use a fake LLM.
        gemini_api_key=None,
    )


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


# --- Phase 2: full API "world" -------------------------------------------------------------

# Wednesday 9 Dec 2026, 21:00 in India: inside the budget week, outside the night-time block.
DEMO_NOW = datetime(2026, 12, 9, 21, 0, tzinfo=ZoneInfo("Asia/Kolkata"))
ADMIN_KEY = "test-admin-key"

# The demo mandate from SPEC §3: "My assistant can spend up to ₹300 a week on food. Never
# after midnight. Ask me for anything above ₹150. Never pay unknown merchants."
DEMO_POLICY = {
    "budget": {"amount_paise": 30_000, "period": "week", "categories": ["food"]},
    "approval_threshold_paise": 15_000,
    "per_txn_max_paise": 50_000,
    "time_windows": {"deny": [{"from": "00:00", "to": "06:00"}]},
    "merchants": {"allow_verified_only": True, "deny_ids": []},
    "timezone": "Asia/Kolkata",
}


class FakeClock:
    """A clock tests can move: `clock.advance(minutes=16)`."""

    def __init__(self, start: datetime):
        self.now = start

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kwargs) -> None:
        self.now += timedelta(**kwargs)


@dataclass
class World:
    http: httpx.AsyncClient
    clock: FakeClock
    sessionmaker: async_sessionmaker[AsyncSession]
    user_id: int
    agent_id: int
    token: str
    policy_id: int
    merchants: dict[str, int]
    app: FastAPI | None = None

    @property
    def rail(self):
        return self.app.state.rail

    async def execute(self) -> int:
        """One worker tick: send every authorized payment to the rail."""
        from app.payments.executor import execute_authorized

        return await execute_authorized(self.sessionmaker, self.rail, self.clock)

    async def reconcile(self, quiet_for_s: int = 0) -> int:
        from app.payments.executor import reconcile

        return await reconcile(
            self.sessionmaker, self.rail, self.clock, timedelta(seconds=quiet_for_s)
        )

    async def deliver(self, event, body: bytes | None = None, headers: dict | None = None):
        """POST a simulated-rail webhook (optionally with a tampered body or headers)."""
        return await self.http.post(
            "/webhooks/simulated",
            content=event.body if body is None else body,
            headers=event.headers if headers is None else headers,
        )

    async def get(self, pr_id: int) -> dict:
        r = await self.http.get(f"/v1/payment-requests/{pr_id}", headers=self.agent_headers)
        return r.json()

    @property
    def agent_headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}

    admin_headers = {"X-Admin-Key": ADMIN_KEY}

    async def pay(
        self,
        amount: int,
        merchant: str = "SnackKart",
        key: str | None = None,
        purpose: str = "lunch",
        headers: dict | None = None,
    ) -> httpx.Response:
        merchant_id = self.merchants.get(merchant, 999_999)
        return await self.http.post(
            "/v1/payment-requests",
            headers=headers or self.agent_headers,
            json={
                "merchant_id": merchant_id,
                "amount_paise": amount,
                "purpose": purpose,
                "idempotency_key": key or f"k-{merchant}-{amount}-{purpose}-{self.clock.now}",
            },
        )

    async def admin(self, method: str, url: str, **kwargs) -> httpx.Response:
        return await self.http.request(method, url, headers=self.admin_headers, **kwargs)

    async def balances(self) -> dict[str, int]:
        from app.ledger import service as ledger

        async with self.sessionmaker() as s:
            out = {}
            for code, kind in (
                ("wallet", ledger.AccountType.ASSET),
                ("wallet_held", ledger.AccountType.ASSET),
            ):
                acc = await ledger.get_or_create_account(s, self.user_id, code, kind)
                out[code] = await ledger.account_balance(s, acc)
            await s.rollback()
            return out

    async def spent(self) -> int:
        """Money that actually left: the agent's spend (expense) account."""
        from app.ledger import service as ledger

        async with self.sessionmaker() as s:
            acc = await ledger.get_or_create_account(
                s, self.user_id, f"agent_spend:{self.agent_id}", ledger.AccountType.EXPENSE
            )
            out = await ledger.account_balance(s, acc)
            await s.rollback()
            return out


async def flush_test_redis() -> None:
    r = Redis.from_url(TEST_REDIS_URL)
    try:
        await r.flushdb()
    finally:
        await r.aclose()


async def build_world(sessionmaker, settings: Settings, clock: FakeClock, http) -> World:
    from app.ledger import service as ledger
    from app.merchants import seed_demo_merchants

    user_id = await create_user(sessionmaker)
    async with sessionmaker() as s, s.begin():
        merchants = await seed_demo_merchants(s)
        await ledger.fund(s, user_id=user_id, amount_paise=100_000, idempotency_key="seed-fund")

    headers = {"X-Admin-Key": ADMIN_KEY}
    r = await http.post(
        "/admin/agents", headers=headers, json={"user_id": user_id, "name": "claude-desktop"}
    )
    assert r.status_code == 201, r.text
    agent = r.json()
    r = await http.post(
        "/admin/policies",
        headers=headers,
        json={"agent_id": agent["agent_id"], "source_text": "demo", "policy": DEMO_POLICY},
    )
    assert r.status_code == 201, r.text
    policy_id = r.json()["policy_id"]
    r = await http.post(f"/admin/policies/{policy_id}/confirm", headers=headers)
    assert r.status_code == 200, r.text
    return World(
        http, clock, sessionmaker, user_id, agent["agent_id"], agent["token"], policy_id, merchants
    )


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock(DEMO_NOW)


@pytest.fixture
def api_settings(settings) -> Settings:
    return settings.model_copy(update={"admin_api_key": ADMIN_KEY, "rate_limit_per_minute": 1000})


@pytest.fixture
async def world(db_engine, sessionmaker, api_settings, clock) -> AsyncIterator[World]:
    await flush_test_redis()
    app = create_app(api_settings, clock=clock)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as http,
    ):
        world = await build_world(sessionmaker, api_settings, clock, http)
        world.app = app
        yield world
