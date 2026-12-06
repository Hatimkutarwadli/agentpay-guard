"""Benchmark the ledger. The numbers go in the README.

    uv run python scripts/bench_ledger.py [N]

Runs against the TEST database (it is wiped first). Measures:
  * write throughput with 1 writer and with 20 concurrent writers (all writes are
    serialized by the ledger lock, so more writers shouldn't mean more throughput)
  * verify_chain() time for N entries
"""

import asyncio
import platform
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.db import make_engine, make_sessionmaker  # noqa: E402
from app.ledger import service  # noqa: E402
from app.ledger.models import User  # noqa: E402
from app.ledger.verify import verify_chain  # noqa: E402
from tests.conftest import TEST_DATABASE_URL, reset_ledger  # noqa: E402


async def main(n: int) -> None:
    engine = make_engine(TEST_DATABASE_URL, pool_size=20, max_overflow=5)
    sm = make_sessionmaker(engine)
    await reset_ledger(engine)
    async with sm() as s, s.begin():
        user = User(name="bench")
        s.add(user)
        await s.flush()
        uid = user.id
        await service._user_accounts(s, uid)

    async def write(i: int) -> None:
        async with sm() as s, s.begin():
            await service.fund(s, user_id=uid, amount_paise=100, idempotency_key=f"b{i}")

    half = n // 2
    t0 = time.perf_counter()
    for i in range(half):
        await write(i)
    seq_s = time.perf_counter() - t0

    sem = asyncio.Semaphore(20)

    async def bounded(i: int) -> None:
        async with sem:
            await write(i)

    t0 = time.perf_counter()
    await asyncio.gather(*(bounded(i) for i in range(half, n)))
    conc_s = time.perf_counter() - t0

    t0 = time.perf_counter()
    async with sm() as s:
        report = await verify_chain(s)
    verify_s = time.perf_counter() - t0
    await reset_ledger(engine)
    await engine.dispose()

    assert report.ok and report.entries_checked == n
    print(f"machine: {platform.system()} {platform.machine()}, Python {platform.python_version()}")
    print(f"writes, 1 writer      : {half / seq_s:8.0f} entries/s  ({half} entries)")
    print(f"writes, 20 writers    : {(n - half) / conc_s:8.0f} entries/s  ({n - half} entries)")
    print(f"verify_chain({n})  : {verify_s:8.2f} s  ({n / verify_s:,.0f} entries/s)")


if __name__ == "__main__":
    asyncio.run(main(int(sys.argv[1]) if len(sys.argv) > 1 else 10_000))
