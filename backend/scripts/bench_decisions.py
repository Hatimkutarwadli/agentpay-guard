"""Policy decision latency (p50 / p95 / p99). The numbers go in the README (SPEC §10).

    uv run python scripts/bench_decisions.py [N]

Two measurements:
  1. engine only: `evaluate()`, the pure function that decides allow / needs_approval / block;
  2. a whole payment request: POST /v1/payment-requests through the FastAPI app in-process
     (token check, rate limit in Redis, per-agent lock, idempotency check, usage from the
     ledger, policy, hold written to the ledger, commit). No network hop: the app is called
     through httpx's ASGI transport, so this is server time, not internet time.

Runs against the TEST database and Redis DB (wiped first), like bench_ledger.py.
"""

import asyncio
import platform
import statistics
import sys
import time
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx  # noqa: E402

from app.config import Settings  # noqa: E402
from app.db import make_engine, make_sessionmaker  # noqa: E402
from app.ledger import service as ledger  # noqa: E402
from app.ledger.models import User  # noqa: E402
from app.main import create_app  # noqa: E402
from app.merchants import seed_demo_merchants  # noqa: E402
from app.policy.engine import MerchantFacts, RequestFacts, evaluate  # noqa: E402
from app.policy.model import Policy  # noqa: E402
from tests.conftest import (  # noqa: E402
    TEST_DATABASE_URL,
    TEST_REDIS_URL,
    flush_test_redis,
    reset_ledger,
)

ADMIN = {"X-Admin-Key": "bench-admin-key"}
# The SPEC §3 mandate's rules, with a budget big enough that N payments don't run out.
POLICY = {
    "budget": {"amount_paise": 10**10, "period": "week", "categories": ["food"]},
    "approval_threshold_paise": 15_000,
    "per_txn_max_paise": 50_000,
    "time_windows": {"deny": [{"from": "00:00", "to": "06:00"}]},
    "merchants": {"allow_verified_only": True, "deny_ids": []},
    "timezone": "Asia/Kolkata",
}
NOW = datetime(2026, 12, 9, 21, 0, tzinfo=ZoneInfo("Asia/Kolkata"))


def pct(xs: list[float], p: float) -> float:
    return statistics.quantiles(xs, n=100, method="inclusive")[int(p) - 1]


def report(name: str, xs: list[float], unit: str, scale: float) -> None:
    print(
        f"{name:28s} n={len(xs):6d}  p50 {pct(xs, 50) * scale:8.3f} {unit}  "
        f"p95 {pct(xs, 95) * scale:8.3f} {unit}  p99 {pct(xs, 99) * scale:8.3f} {unit}"
    )


def bench_engine(n: int) -> None:
    policy = Policy.parse(POLICY)
    merchant = MerchantFacts(1, "food", True)
    times = []
    for i in range(n):
        amount = 5_000 + (i % 20) * 1_000  # ₹50..₹240: both allow and needs_approval
        t0 = time.perf_counter()
        evaluate(policy, RequestFacts(1, amount), merchant, usage_paise=i * 100, now=NOW)
        times.append(time.perf_counter() - t0)
    report("engine evaluate()", times, "µs", 1e6)


async def bench_requests(n: int) -> None:
    engine = make_engine(TEST_DATABASE_URL)
    await reset_ledger(engine)
    await flush_test_redis()
    sm = make_sessionmaker(engine)
    async with sm() as s, s.begin():
        user = User(name="bench")
        s.add(user)
        await s.flush()
        merchants = await seed_demo_merchants(s)
        await ledger.fund(s, user_id=user.id, amount_paise=10**10, idempotency_key="bench-fund")
        uid = user.id
    await engine.dispose()

    settings = Settings(
        app_env="test",
        database_url=TEST_DATABASE_URL,
        redis_url=TEST_REDIS_URL,
        worker_enabled=False,
        admin_api_key=ADMIN["X-Admin-Key"],
        rate_limit_per_minute=10**6,
        gemini_api_key=None,
    )
    # The clock moves 16 minutes per request, so the split-payment window (15 min) doesn't
    # turn every request into needs_approval, and some land in the 00:00-06:00 block.
    clock = {"now": NOW.astimezone(UTC)}
    app = create_app(settings, clock=lambda: clock["now"])
    transport = httpx.ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url="http://bench") as http,
    ):
        r = await http.post("/admin/agents", headers=ADMIN, json={"user_id": uid, "name": "b"})
        agent = r.json()
        pol = await http.post(
            "/admin/policies",
            headers=ADMIN,
            json={"agent_id": agent["agent_id"], "source_text": "bench", "policy": POLICY},
        )
        await http.post(f"/admin/policies/{pol.json()['policy_id']}/confirm", headers=ADMIN)
        auth = {"Authorization": f"Bearer {agent['token']}"}
        merchant_ids = [merchants[name] for name in ("SnackKart", "Chai Corner", "Roadside Rolls")]

        times, decisions = [], Counter()
        for i in range(n + 50):  # the first 50 warm up connection pools; not counted
            body = {
                "merchant_id": merchant_ids[i % 3],  # Roadside Rolls is unverified → block
                "amount_paise": 5_000 + (i % 20) * 1_000,
                "purpose": "bench",
                "idempotency_key": f"bench-{i}",
            }
            clock["now"] += timedelta(minutes=16)
            t0 = time.perf_counter()
            r = await http.post("/v1/payment-requests", headers=auth, json=body)
            dt = time.perf_counter() - t0
            assert r.status_code == 201, r.text
            if i >= 50:
                times.append(dt)
                decisions[r.json()["decision"]] += 1
    report("POST /v1/payment-requests", times, "ms", 1e3)
    print("  decisions:", dict(decisions))


def main() -> None:
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 1000
    print(f"{platform.system()} {platform.machine()}, Python {platform.python_version()}")
    bench_engine(n * 100)
    asyncio.run(bench_requests(n))


if __name__ == "__main__":
    main()
