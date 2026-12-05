"""`/health`: reports whether the API *and its dependencies* are usable.

A health check that only returns "ok" proves the process is alive, not that it can serve
requests. This one pings Postgres and Redis and returns 503 if either is down, so a load
balancer or Docker healthcheck stops sending traffic to a broken instance.
"""

import asyncio

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text

router = APIRouter()


async def _check_db(request: Request) -> bool:
    try:
        async with request.app.state.engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


async def _check_redis(request: Request) -> bool:
    try:
        return bool(await request.app.state.redis.ping())
    except Exception:
        return False


async def _with_timeout(coro, timeout_s: float) -> bool:
    try:
        return await asyncio.wait_for(coro, timeout=timeout_s)
    except TimeoutError:
        return False


@router.get("/health")
async def health(request: Request) -> JSONResponse:
    timeout = request.app.state.settings.health_check_timeout_s
    db_ok, redis_ok = await asyncio.gather(
        _with_timeout(_check_db(request), timeout),
        _with_timeout(_check_redis(request), timeout),
    )
    healthy = db_ok and redis_ok
    body = {
        "status": "ok" if healthy else "degraded",
        "db": "ok" if db_ok else "down",
        "redis": "ok" if redis_ok else "down",
    }
    return JSONResponse(body, status_code=200 if healthy else 503)
