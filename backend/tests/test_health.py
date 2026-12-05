"""`/health` must report real dependency status, not just "the process is alive"."""


async def test_health_ok_when_db_and_redis_are_up(client):
    resp = await client.get("/health")

    assert resp.status_code == 200
    assert resp.json() == {"status": "ok", "db": "ok", "redis": "ok"}


async def test_health_returns_503_when_redis_is_down(settings, make_client):
    # Port 1 has nothing listening, so every Redis call fails fast.
    broken = settings.model_copy(update={"redis_url": "redis://localhost:1/0"})
    app, http = await make_client(broken)

    async with app.router.lifespan_context(app), http:
        resp = await http.get("/health")

    assert resp.status_code == 503
    assert resp.json() == {"status": "degraded", "db": "ok", "redis": "down"}


async def test_health_returns_503_when_db_is_down(settings, make_client):
    broken = settings.model_copy(
        update={"database_url": "postgresql+asyncpg://agentpay:agentpay@localhost:1/nope"}
    )
    app, http = await make_client(broken)

    async with app.router.lifespan_context(app), http:
        resp = await http.get("/health")

    assert resp.status_code == 503
    assert resp.json() == {"status": "degraded", "db": "down", "redis": "ok"}
