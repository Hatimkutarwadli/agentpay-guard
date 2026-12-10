"""make seed is safe to run repeatedly."""

import pytest

from app.seed import DEMO_FUNDING_PAISE, seed, top_up

pytestmark = pytest.mark.asyncio


async def test_seed_twice_funds_once(sessionmaker):
    for _ in range(2):
        async with sessionmaker() as s, s.begin():
            user_id, merchants, wallet = await seed(s)
    assert wallet == DEMO_FUNDING_PAISE
    assert set(merchants) == {"SnackKart", "Chai Point", "Roadside Rolls", "GadgetHub"}
    async with sessionmaker() as s, s.begin():
        assert (await seed(s))[0] == user_id


async def test_each_top_up_adds_one_funding_entry(sessionmaker):
    async with sessionmaker() as s, s.begin():
        user_id, _, _ = await seed(s)
    for expected in (2, 3):
        async with sessionmaker() as s, s.begin():
            wallet = await top_up(s, user_id)
        assert wallet == expected * DEMO_FUNDING_PAISE
    async with sessionmaker() as s, s.begin():
        await seed(s)  # seeding again still doesn't fund a second time
        assert (await top_up(s, user_id)) == 4 * DEMO_FUNDING_PAISE
