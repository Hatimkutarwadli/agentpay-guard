"""make seed is safe to run repeatedly."""

import pytest

from app.seed import DEMO_FUNDING_PAISE, seed

pytestmark = pytest.mark.asyncio


async def test_seed_twice_funds_once(sessionmaker):
    for _ in range(2):
        async with sessionmaker() as s, s.begin():
            user_id, merchants, wallet = await seed(s)
    assert wallet == DEMO_FUNDING_PAISE
    assert set(merchants) == {"SnackKart", "Chai Point", "Roadside Rolls", "GadgetHub"}
    async with sessionmaker() as s, s.begin():
        assert (await seed(s))[0] == user_id
