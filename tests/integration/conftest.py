"""Integration fixtures: a real PostgreSQL named by PRAXIS_TEST_DATABASE_URL.

Skipped when it is unset, so `pytest tests/unit` stays dependency-free and
CI's Postgres service (or a local `docker compose up -d db`) enables these.
"""
import os

import pytest
import pytest_asyncio
from pgqueuer import AsyncpgDriver, Queries

from praxis.config import Settings
from praxis.persistence.db import PostgresStore
from praxis.persistence.models import Base, Task

URL = os.environ.get("PRAXIS_TEST_DATABASE_URL")

pytestmark = pytest.mark.skipif(URL is None, reason="PRAXIS_TEST_DATABASE_URL not set")


@pytest_asyncio.fixture
async def store():
    if URL is None:
        pytest.skip("PRAXIS_TEST_DATABASE_URL not set")
    store = PostgresStore(Settings(database_url=URL))
    async with store._engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all, tables=[Task.__table__])
        # The queue schema is PgQueuer's own DDL (Liquibase 0011 in a real
        # deployment); installed here the same way if this database lacks it.
        raw = (await conn.get_raw_connection()).driver_connection
        queries = Queries(AsyncpgDriver(raw))
        if not await queries.schema_is_installed():
            await queries.install()
        await conn.exec_driver_sql("TRUNCATE pgqueuer, pgqueuer_log, tasks")
    yield store
    await store.dispose()
