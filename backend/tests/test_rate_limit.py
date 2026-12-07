"""Per-agent rate limit (Redis), failing closed when Redis is unavailable."""

import httpx
import pytest

from app.main import create_app
from tests.conftest import build_world, flush_test_redis

pytestmark = pytest.mark.asyncio


async def make_world(db_engine, sessionmaker, settings, clock):
    app = create_app(settings, clock=clock)
    ctx = app.router.lifespan_context(app)
    await ctx.__aenter__()
    http = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
    world = await build_world(sessionmaker, settings, clock, http)
    return world, ctx, http


async def test_requests_over_the_limit_get_429(db_engine, sessionmaker, api_settings, clock):
    await flush_test_redis()
    settings = api_settings.model_copy(update={"rate_limit_per_minute": 5})
    world, ctx, http = await make_world(db_engine, sessionmaker, settings, clock)
    try:
        codes = [(await world.pay(100, key=f"r{i}")).status_code for i in range(6)]
        assert codes == [201] * 5 + [429]
        r = await world.pay(100, key="r-extra")
        assert r.status_code == 429 and int(r.headers["retry-after"]) > 0

        clock.advance(minutes=1)  # new window
        assert (await world.pay(100, key="r-next-minute")).status_code == 201
    finally:
        await http.aclose()
        await ctx.__aexit__(None, None, None)


async def test_limit_is_per_agent(db_engine, sessionmaker, api_settings, clock):
    await flush_test_redis()
    settings = api_settings.model_copy(update={"rate_limit_per_minute": 2})
    world, ctx, http = await make_world(db_engine, sessionmaker, settings, clock)
    try:
        for i in range(2):
            await world.pay(100, key=f"a{i}")
        assert (await world.pay(100, key="a-over")).status_code == 429
        r = await world.admin("POST", "/admin/agents", json={"user_id": world.user_id, "name": "b"})
        other = {"Authorization": f"Bearer {r.json()['token']}"}
        # The other agent has its own counter (it has no policy, so it's blocked, but not 429).
        assert (await world.pay(100, key="b0", headers=other)).status_code == 201
    finally:
        await http.aclose()
        await ctx.__aexit__(None, None, None)


async def test_redis_down_means_no_payments(db_engine, sessionmaker, api_settings, clock):
    """Fail closed: without the rate limiter, refuse rather than allow unlimited requests."""
    await flush_test_redis()
    world, ctx, http = await make_world(db_engine, sessionmaker, api_settings, clock)
    await http.aclose()
    await ctx.__aexit__(None, None, None)

    broken = api_settings.model_copy(update={"redis_url": "redis://localhost:1/0"})
    app = create_app(broken, clock=clock)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as http2,
    ):
        world.http = http2
        r = await world.pay(100, key="no-redis")
        assert r.status_code == 503
    assert await world.balances() == {"wallet": 100_000, "wallet_held": 0}
