"""Phase 4 decision C: a dev-only movable clock for the "blocked at 1 am" demo."""

import httpx
import pytest

from app.config import Settings
from app.main import create_app
from tests.conftest import ADMIN_KEY, build_world, flush_test_redis


def test_offset_setting_is_refused_outside_dev():
    with pytest.raises(ValueError, match="DEV_CLOCK_OFFSET_MINUTES"):
        Settings(app_env="test", dev_clock_offset_minutes=60)
    with pytest.raises(ValueError, match="DEV_CLOCK_ENABLED"):
        Settings(app_env="prod", dev_clock_enabled=True, admin_api_key="x", sim_webhook_secret="y")


async def test_dev_clock_is_off_in_dev_unless_enabled(api_settings):
    """A deployment that forgets APP_ENV (default "dev") must not get the time machine."""
    app = create_app(api_settings.model_copy(update={"app_env": "dev"}))
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as http,
    ):
        r = await http.post(
            "/admin/dev/clock", headers={"X-Admin-Key": ADMIN_KEY}, json={"at_local": "01:00"}
        )
        assert r.status_code == 404


async def test_endpoint_does_not_exist_outside_dev(world):
    r = await world.admin("POST", "/admin/dev/clock", json={"at_local": "01:00"})
    assert r.status_code == 404


async def test_jump_to_1am_blocks_then_back_to_real_time(db_engine, sessionmaker, api_settings):
    """The SPEC demo at any time of day: jump to 01:00 IST → ₹120 is blocked by the night rule."""
    await flush_test_redis()
    settings = api_settings.model_copy(update={"app_env": "dev", "dev_clock_enabled": True})
    app = create_app(settings)  # no test clock passed in → the dev movable clock is used
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as http,
    ):
        admin = {"X-Admin-Key": ADMIN_KEY}
        r = await http.post("/admin/dev/clock", headers=admin, json={"at_local": "01:00"})
        assert r.status_code == 200 and r.json()["now_local"].endswith("01:00")
        world = await build_world(sessionmaker, settings, app.state.clock, http)
        body = (await world.pay(12_000, key="1am")).json()
        assert body["decision"] == "block"
        assert body["reasons"][0]["rule"] == "time_windows.deny"

        r = await http.post("/admin/dev/clock", headers=admin, json={"offset_minutes": 0})
        assert r.json()["offset_minutes"] == 0
        bad = await http.post("/admin/dev/clock", headers=admin, json={"at_local": "25:00"})
        assert bad.status_code == 422
        both = await http.post(
            "/admin/dev/clock", headers=admin, json={"at_local": "01:00", "offset_minutes": 5}
        )
        assert both.status_code == 422
