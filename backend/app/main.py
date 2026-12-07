"""FastAPI app factory.

`create_app(settings, clock)` builds a fresh app with its own DB engine and Redis client.
Tests pass their own settings (test database, broken Redis URL, ...) and a controllable
clock instead of patching globals.
"""

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime

from fastapi import FastAPI
from redis.asyncio import Redis

import app.models  # noqa: F401  (register every table before anything queries)
from app.api.admin_routes import router as admin_router
from app.api.agent_routes import router as agent_router
from app.config import Settings
from app.db import make_engine, make_sessionmaker
from app.health import router as health_router
from app.ratelimit import RateLimiter


def _utc_now() -> datetime:
    return datetime.now(UTC)


def create_app(
    settings: Settings | None = None, clock: Callable[[], datetime] = _utc_now
) -> FastAPI:
    settings = settings or Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        # Startup: create connection pools once, share them across requests.
        engine = make_engine(settings.database_url)
        redis = Redis.from_url(settings.redis_url, socket_connect_timeout=2, socket_timeout=2)
        app.state.settings = settings
        app.state.clock = clock
        app.state.engine = engine
        app.state.sessionmaker = make_sessionmaker(engine)
        app.state.redis = redis
        app.state.rate_limiter = RateLimiter(redis, settings.rate_limit_per_minute)
        try:
            yield
        finally:
            # Shutdown: close pools cleanly so connections aren't leaked.
            await redis.aclose()
            await engine.dispose()

    app = FastAPI(title="AgentPay Guard", version="0.2.0", lifespan=lifespan)
    app.include_router(health_router)
    app.include_router(agent_router)
    app.include_router(admin_router)
    return app


app = create_app()
