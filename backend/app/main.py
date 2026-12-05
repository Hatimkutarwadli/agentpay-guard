"""FastAPI app factory.

`create_app(settings)` builds a fresh app with its own DB engine and Redis client. Tests pass
their own settings (test database, broken Redis URL, ...) instead of patching globals.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from redis.asyncio import Redis

from app.config import Settings
from app.db import make_engine, make_sessionmaker
from app.health import router as health_router


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        # Startup: create connection pools once, share them across requests.
        engine = make_engine(settings.database_url)
        redis = Redis.from_url(settings.redis_url, socket_connect_timeout=2)
        app.state.settings = settings
        app.state.engine = engine
        app.state.sessionmaker = make_sessionmaker(engine)
        app.state.redis = redis
        try:
            yield
        finally:
            # Shutdown: close pools cleanly so connections aren't leaked.
            await redis.aclose()
            await engine.dispose()

    app = FastAPI(title="AgentPay Guard", version="0.1.0", lifespan=lifespan)
    app.include_router(health_router)
    return app


app = create_app()
