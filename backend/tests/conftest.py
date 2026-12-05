"""Shared test fixtures.

Tests never touch the dev database: they use TEST_DATABASE_URL (a separate database) and
TEST_REDIS_URL (a separate Redis DB number). Both default to the docker compose setup.
"""

import os
from collections.abc import AsyncIterator

import httpx
import pytest
from fastapi import FastAPI

from app.config import Settings
from app.main import create_app

TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL", "postgresql+asyncpg://agentpay:agentpay@localhost:5433/agentpay_test"
)
TEST_REDIS_URL = os.environ.get("TEST_REDIS_URL", "redis://localhost:6379/1")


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
