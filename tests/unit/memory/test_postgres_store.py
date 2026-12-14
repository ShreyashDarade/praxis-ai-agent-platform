"""Engine sharing and pool sizing - constructs engines, never connects."""
import asyncio

import pytest

from praxis.config import Settings
from praxis.persistence import db
from praxis.persistence.db import PostgresStore, dispose_shared_engines

URL = "postgresql+asyncpg://u:p@localhost:5432/d"


def _settings(**overrides) -> Settings:
    return Settings(database_url=URL, **overrides)


def test_unshared_stores_each_get_their_own_engine_and_dispose_closes_it():
    async def run():
        settings = _settings(db_shared_engine=False)  # independent of PRAXIS_DB_SHARED_ENGINE
        a, b = PostgresStore(settings), PostgresStore(settings)
        assert a._engine is not b._engine
        await a.dispose()
        await b.dispose()

    asyncio.run(run())


def test_shared_stores_reuse_one_engine_and_dispose_is_a_no_op():
    async def run():
        settings = _settings(db_shared_engine=True)
        a, b = PostgresStore(settings), PostgresStore(settings)
        assert a._engine is b._engine
        await a.dispose()  # must NOT tear down the pool b still uses
        assert db._SHARED_ENGINES
        await dispose_shared_engines()
        assert not db._SHARED_ENGINES

    asyncio.run(run())


def test_pool_settings_reach_the_engine():
    async def run():
        store = PostgresStore(_settings(db_pool_size=3, db_max_overflow=7))
        pool = store._engine.pool
        assert pool.size() == 3
        assert pool._max_overflow == 7
        await store.dispose()

    asyncio.run(run())


@pytest.mark.parametrize("field", ["db_pool_size", "db_pool_timeout_seconds"])
def test_invalid_pool_values_are_rejected(field):
    with pytest.raises(ValueError):
        _settings(**{field: 0})
