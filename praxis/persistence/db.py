"""Async engine/session factory - the RelationalStore implementation (spec §2)."""

from __future__ import annotations

import asyncio
import weakref
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from praxis.config import Settings
from praxis.core.interfaces import HealthStatus, RelationalStore

# Process-wide engines, used only when `Settings.db_shared_engine` is on.
# Keyed by (url, event-loop id): an asyncpg connection is bound to the
# loop that opened it, so two loops (a test client's, the server's) must
# not share a pool.
_SHARED_ENGINES: dict[tuple[str, int], AsyncEngine] = {}


_LOOPS: dict[tuple[str, int], weakref.ref | None] = {}


def _current_loop_ref():
    try:
        return weakref.ref(asyncio.get_running_loop())
    except RuntimeError:
        return None


def _loop_id() -> int:
    try:
        return id(asyncio.get_running_loop())
    except RuntimeError:
        return 0


def _build_engine(settings: Settings) -> AsyncEngine:
    return create_async_engine(
        settings.database_url,
        pool_pre_ping=True,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_timeout=settings.db_pool_timeout_seconds,
        pool_recycle=settings.db_pool_recycle_seconds,
    )


async def dispose_shared_engines() -> None:
    """Closes every shared engine. Called once from the app's shutdown."""
    engines = list(_SHARED_ENGINES.values())
    _SHARED_ENGINES.clear()
    for engine in engines:
        await engine.dispose()


class PostgresStore(RelationalStore):
    def __init__(self, settings: Settings) -> None:
        if settings.db_shared_engine:
            key = (settings.database_url, _loop_id())
            engine = _SHARED_ENGINES.get(key)
            loop = _LOOPS.get(key)
            if engine is not None and loop is not None and (loop() is None or loop().is_closed()):
                # id() of a dead loop can be reused by a new one: never hand out an engine
                # whose connections belong to a loop that no longer runs.
                _SHARED_ENGINES.pop(key, None)
                engine = None
            if engine is None:
                engine = _SHARED_ENGINES[key] = _build_engine(settings)
                _LOOPS[key] = _current_loop_ref()
            self._engine = engine
            self._shared = True
        else:
            self._engine = _build_engine(settings)
            self._shared = False
        self._session_factory = async_sessionmaker(self._engine, expire_on_commit=False)

    @asynccontextmanager
    async def session(self) -> AsyncIterator[AsyncSession]:
        async with self._session_factory() as session:
            yield session

    async def health(self) -> HealthStatus:
        try:
            async with self.session() as session:
                await session.execute(text("SELECT 1"))
            return HealthStatus(name="database", healthy=True)
        except Exception as exc:  # noqa: BLE001 - a health check must never raise
            return HealthStatus(name="database", healthy=False, detail=str(exc))

    async def dispose(self) -> None:
        # A shared engine outlives any one store: the ~55 call sites that
        # `dispose()` after each request must not tear down the pool the
        # next request is about to use. `dispose_shared_engines()` closes
        # it at shutdown.
        if self._shared:
            return
        await self._engine.dispose()
