"""Phase 6: the dashboard's read endpoints and the public anchor list."""

from datetime import date

import pytest

from app.ledger.verify import create_anchor
from tests.test_ledger_tamper import as_attacker

ADMIN_GETS = [
    "/admin/users",
    "/admin/agents",
    "/admin/agents/1/limits",
    "/admin/policies",
    "/admin/payment-requests",
    "/admin/ledger",
    "/admin/clock",
]


@pytest.mark.parametrize("url", ADMIN_GETS)
async def test_every_dashboard_endpoint_needs_the_admin_key(world, url):
    assert (await world.http.get(url)).status_code in (401, 403)
    assert (await world.http.get(url, headers=world.agent_headers)).status_code in (401, 403)


async def test_verify_needs_the_admin_key(world):
    assert (await world.http.post("/admin/ledger/verify")).status_code in (401, 403)


async def test_users_and_agents(world):
    users = (await world.admin("GET", "/admin/users")).json()["items"]
    assert world.user_id in [u["id"] for u in users]
    [agent] = [
        a
        for a in (await world.admin("GET", "/admin/agents")).json()["items"]
        if a["agent_id"] == world.agent_id
    ]
    assert agent["active"] is True and agent["revoked_at"] is None
    assert agent["active_policy_id"] == world.policy_id
    assert world.token not in str(agent) and "token_hash" not in agent  # prefix only

    await world.admin("POST", f"/admin/agents/{world.agent_id}/revoke")
    [agent] = [
        a
        for a in (await world.admin("GET", "/admin/agents")).json()["items"]
        if a["agent_id"] == world.agent_id
    ]
    assert agent["active"] is False and agent["revoked_at"] is not None


async def test_owner_sees_the_same_limits_as_the_agent(world):
    await world.pay(12_000, key="lunch")
    owner = (await world.admin("GET", f"/admin/agents/{world.agent_id}/limits")).json()
    agent = (await world.http.get("/v1/limits", headers=world.agent_headers)).json()
    assert owner == agent and owner["budget"]["used_paise"] == 12_000
    assert (await world.admin("GET", "/admin/agents/999999/limits")).status_code == 404


async def test_agent_without_a_policy(world):
    new = await world.admin("POST", "/admin/agents", json={"user_id": world.user_id, "name": "x"})
    limits = await world.admin("GET", f"/admin/agents/{new.json()['agent_id']}/limits")
    assert limits.json() == {
        "active_policy": False,
        "message": "no active policy: every payment is blocked",
    }


async def test_policies_with_a_code_built_summary(world):
    items = (await world.admin("GET", f"/admin/policies?agent_id={world.agent_id}")).json()["items"]
    [active] = [p for p in items if p["status"] == "active"]
    assert active["policy_id"] == world.policy_id
    assert "Spending cap: ₹300 per week, only at merchants in: food." in active["summary"]
    assert "Payments above ₹150 need your approval." in active["summary"]
    none = (await world.admin("GET", "/admin/policies?agent_id=999999")).json()["items"]
    assert none == []


async def test_payment_requests_newest_first_with_the_untrusted_note(world):
    await world.pay(12_000, key="a", purpose="lunch")
    await world.pay(15_000, key="b", purpose="<img src=x onerror=alert(1)>")
    items = (await world.admin("GET", "/admin/payment-requests")).json()["items"]
    assert [i["amount_paise"] for i in items[:2]] == [15_000, 12_000]
    assert items[0]["purpose_untrusted"] == "<img src=x onerror=alert(1)>"  # data, as typed
    assert items[0]["agent_id"] == world.agent_id
    assert items[0]["decision"] == "needs_approval"  # split rule: ₹270 to one merchant
    one = await world.admin("GET", "/admin/payment-requests?limit=1&agent_id=999999")
    assert one.json()["items"] == []


@pytest.mark.parametrize("query", ["limit=0", "limit=101", "before_seq=0"])
async def test_paging_limits_are_checked(world, query):
    url = "/admin/ledger" if "seq" in query else "/admin/payment-requests"
    assert (await world.admin("GET", f"{url}?{query}")).status_code == 422


async def test_ledger_entries_with_postings_and_paging(world):
    await world.pay(12_000, key="lunch")  # a hold entry on top of the funding entry
    page = (await world.admin("GET", "/admin/ledger?limit=1")).json()
    [hold] = page["items"]
    assert hold["kind"] == "hold" and hold["payment_request_id"] is not None
    debits = sum(p["amount_paise"] for p in hold["postings"] if p["direction"] == "debit")
    credits = sum(p["amount_paise"] for p in hold["postings"] if p["direction"] == "credit")
    assert debits == credits == 12_000
    assert {p["account_code"] for p in hold["postings"]} == {"wallet", "wallet_held"}
    nxt = await world.admin("GET", f"/admin/ledger?limit=1&before_seq={page['next_before_seq']}")
    [older] = nxt.json()["items"]
    assert older["seq"] == hold["seq"] - 1 and older["entry_hash"] == hold["prev_hash"]


async def test_verify_ok_then_detects_tampering(world, db_engine):
    await world.pay(12_000, key="lunch")
    ok = (await world.admin("POST", "/admin/ledger/verify")).json()
    assert ok["ok"] is True and ok["entries_checked"] >= 2 and ok["elapsed_ms"] >= 0
    await as_attacker(db_engine, "UPDATE postings SET amount_paise = amount_paise + 1")
    bad = (await world.admin("POST", "/admin/ledger/verify")).json()
    assert bad["ok"] is False and bad["first_bad_seq"] is not None and bad["reason"]


async def test_public_anchors_need_no_key_and_show_only_hashes(world, tmp_path):
    assert (await world.http.get("/public/anchors")).json() == {"items": []}
    async with world.sessionmaker() as s, s.begin():
        await create_anchor(s, date(2099, 1, 1), tz="Asia/Kolkata", export_dir=tmp_path)
    [anchor] = (await world.http.get("/public/anchors")).json()["items"]
    assert set(anchor) == {"anchor_date", "last_seq", "root_hash", "created_at"}
    assert len(anchor["root_hash"]) == 64


async def test_clock_is_the_apps_clock(world):
    body = (await world.admin("GET", "/admin/clock")).json()
    assert body == {"now": world.clock.now.isoformat(), "dev_clock": False, "offset_minutes": None}
    world.clock.advance(days=7)
    assert (await world.admin("GET", "/admin/clock")).json()["now"] == world.clock.now.isoformat()


async def test_activity_never_shows_an_expired_approval_as_pending(world):
    body = (await world.pay(22_000, key="party")).json()
    world.clock.advance(minutes=16)  # the approval lasts 15 minutes
    items = (await world.admin("GET", "/admin/payment-requests")).json()["items"]
    [row] = [i for i in items if i["payment_request_id"] == body["payment_request_id"]]
    assert row["state"] == "expired"
    assert await world.balances() == {"wallet": 100_000, "wallet_held": 0}  # hold released
