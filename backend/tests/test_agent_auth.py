"""Agent tokens: hashed, scoped, expiring, revocable, with revocation taking effect immediately."""

import pytest
from sqlalchemy import select

from app.agents.models import Agent
from app.agents.tokens import hash_token

pytestmark = pytest.mark.asyncio


async def limits(world, headers=None):
    return await world.http.get("/v1/limits", headers=headers or world.agent_headers)


async def test_valid_token_works(world):
    r = await limits(world)
    assert r.status_code == 200 and r.json()["active_policy"] is True


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Bearer "},
        {"Authorization": "Bearer apg_not-a-real-token"},
        {"Authorization": "Basic dXNlcjpwYXNz"},
    ],
)
async def test_missing_or_wrong_token_is_401(world, headers):
    r = await world.http.get("/v1/limits", headers=headers)
    assert r.status_code == 401
    assert r.headers["www-authenticate"] == "Bearer"


async def test_revoked_token_fails_on_the_very_next_request(world):
    assert (await world.pay(1_000)).status_code == 201
    r = await world.admin("POST", f"/admin/agents/{world.agent_id}/revoke")
    assert r.status_code == 200
    # No cache to wait for: the next request is refused.
    assert (await world.pay(1_000, key="after-revoke")).status_code == 401
    assert (await limits(world)).status_code == 401


async def test_expired_token_is_401(world):
    world.clock.advance(days=30, seconds=1)  # default TTL is 30 days
    assert (await limits(world)).status_code == 401


async def test_token_just_before_expiry_still_works(world):
    world.clock.advance(days=30, seconds=-1)
    assert (await limits(world)).status_code == 200


async def test_missing_scope_is_403(world):
    r = await world.admin(
        "POST",
        "/admin/agents",
        json={"user_id": world.user_id, "name": "read-only", "scopes": ["limits:read"]},
    )
    headers = {"Authorization": f"Bearer {r.json()['token']}"}
    assert (await limits(world, headers)).status_code == 200
    r = await world.pay(1_000, headers=headers)
    assert r.status_code == 403 and "payments:request" in r.json()["detail"]


async def test_only_the_hash_is_stored(world):
    async with world.sessionmaker() as s:
        agent = await s.scalar(select(Agent).where(Agent.id == world.agent_id))
    assert world.token not in (agent.token_hash, agent.token_prefix)
    assert agent.token_hash == hash_token(world.token)
    # A stolen database row is useless as a credential: the hash isn't the token.
    r = await limits(world, {"Authorization": f"Bearer {agent.token_hash}"})
    assert r.status_code == 401


async def test_unknown_scope_is_rejected(world):
    r = await world.admin(
        "POST", "/admin/agents", json={"user_id": world.user_id, "name": "x", "scopes": ["god"]}
    )
    assert r.status_code == 422


@pytest.mark.parametrize("key", [None, "wrong-key"])
async def test_admin_endpoints_need_the_admin_key(world, key):
    headers = {} if key is None else {"X-Admin-Key": key}
    r = await world.http.post(f"/admin/agents/{world.agent_id}/revoke", headers=headers)
    assert r.status_code == 401


async def test_agent_token_is_not_an_admin_key(world):
    r = await world.http.post(
        f"/admin/agents/{world.agent_id}/revoke", headers={"X-Admin-Key": world.token}
    )
    assert r.status_code == 401


async def test_token_ttl_is_configurable(world):
    r = await world.admin(
        "POST", "/admin/agents", json={"user_id": world.user_id, "name": "short", "ttl_days": 1}
    )
    headers = {"Authorization": f"Bearer {r.json()['token']}"}
    world.clock.advance(days=1, seconds=1)
    assert (await limits(world, headers)).status_code == 401
