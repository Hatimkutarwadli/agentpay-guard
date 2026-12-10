"""FastAPI app factory.

`create_app(settings, clock)` builds a fresh app with its own DB engine and Redis client.
Tests pass their own settings (test database, broken Redis URL, ...) and a controllable
clock instead of patching globals.
"""

import asyncio
import contextlib
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

import httpx
from fastapi import FastAPI
from redis.asyncio import Redis

import app.models  # noqa: F401  (register every table before anything queries)
from app.api.admin_routes import router as admin_router
from app.api.agent_routes import router as agent_router
from app.api.dashboard_routes import public_router
from app.api.dashboard_routes import router as dashboard_router
from app.api.explain_routes import router as explain_router
from app.api.predictor_routes import router as predictor_router
from app.api.webhook_routes import router as webhook_router
from app.compiler.llm import LLM, GeminiLLM
from app.config import Settings
from app.db import make_engine, make_sessionmaker
from app.devclock import OffsetClock
from app.explainer.embed import Embedder, GeminiEmbedder
from app.health import router as health_router
from app.payments.executor import worker_loop
from app.predictor.model import DEFAULT_MODEL_PATH, LinearModel
from app.rails import build_rail, build_verifiers
from app.ratelimit import RateLimiter


def _utc_now() -> datetime:
    return datetime.now(UTC)


def create_app(
    settings: Settings | None = None,
    clock: Callable[[], datetime] = _utc_now,
    llm: LLM | None = None,
    embedder: Embedder | None = None,
    predictor: LinearModel | None = None,
) -> FastAPI:
    settings = settings or Settings()
    # Movable demo clock: only in dev, only when switched on, and only when no test clock was
    # passed in.
    dev_clock = None
    if clock is _utc_now and settings.app_env == "dev" and settings.dev_clock_enabled:
        dev_clock = OffsetClock(_utc_now, timedelta(minutes=settings.dev_clock_offset_minutes))
        clock = dev_clock

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        # Startup: create connection pools once, share them across requests.
        engine = make_engine(settings.database_url)
        redis = Redis.from_url(settings.redis_url, socket_connect_timeout=2, socket_timeout=2)
        app.state.settings = settings
        app.state.clock = clock
        app.state.dev_clock = dev_clock  # None outside dev
        app.state.engine = engine
        app.state.sessionmaker = make_sessionmaker(engine)
        app.state.redis = redis
        app.state.rate_limiter = RateLimiter(redis, settings.rate_limit_per_minute)

        # The simulated rail delivers its webhooks to this same app, in-process, through the
        # real webhook route (signature check included). No network or open port needed.
        internal = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://internal"
        )

        async def send_to_self(body: bytes, headers: dict[str, str]) -> None:
            await internal.post("/webhooks/simulated", content=body, headers=headers)

        app.state.rail = build_rail(
            settings, clock, sender=send_to_self if settings.worker_enabled else None
        )
        app.state.webhook_verifiers = build_verifiers(settings)
        # Policy Compiler's LLM: the one passed in (tests), else Gemini if a key is set, else
        # None (the compile endpoint then answers 503; everything else works without it).
        # The Explainer (Phase 7) uses the same LLM plus an embedder, chosen the same way.
        llm_http = None
        app.state.llm = llm
        app.state.embedder = embedder
        if settings.gemini_api_key and (llm is None or embedder is None):
            llm_http = httpx.AsyncClient(timeout=settings.gemini_timeout_s)
            if llm is None:
                app.state.llm = GeminiLLM(
                    llm_http,
                    settings.gemini_api_key,
                    settings.gemini_model,
                    settings.gemini_base_url,
                )
            if embedder is None:
                app.state.embedder = GeminiEmbedder(
                    llm_http,
                    settings.gemini_api_key,
                    settings.gemini_embedding_model,
                    settings.embedding_dim,
                    settings.gemini_base_url,
                )
        # Approval Predictor (Phase 8): the model passed in (tests), else the committed file.
        # A malformed file stops startup (better than scoring with wrong weights); a missing
        # default file just means no model, and auto-approve never fires.
        app.state.predictor = predictor
        if predictor is None:
            path = settings.predictor_model_file or DEFAULT_MODEL_PATH
            if settings.predictor_model_file or DEFAULT_MODEL_PATH.exists():
                app.state.predictor = LinearModel.load(path)
        worker = None
        if settings.worker_enabled:
            worker = asyncio.create_task(
                worker_loop(
                    app.state.sessionmaker,
                    app.state.rail,
                    clock,
                    poll_s=settings.worker_poll_s,
                    reconcile_after=timedelta(seconds=settings.reconcile_after_s),
                )
            )
        try:
            yield
        finally:
            # Shutdown: stop the worker, then close pools cleanly so nothing is leaked.
            if worker is not None:
                worker.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await worker
            if hasattr(app.state.rail, "aclose"):
                await app.state.rail.aclose()
            await internal.aclose()
            if llm_http is not None:
                await llm_http.aclose()
            await redis.aclose()
            await engine.dispose()

    app = FastAPI(title="AgentPay Guard", version="0.8.0", lifespan=lifespan)
    app.include_router(health_router)
    app.include_router(agent_router)
    app.include_router(admin_router)
    app.include_router(dashboard_router)
    app.include_router(explain_router)
    app.include_router(predictor_router)
    app.include_router(public_router)
    app.include_router(webhook_router)
    return app


app = create_app()
