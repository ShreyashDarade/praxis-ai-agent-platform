# praxis/scheduling/scheduler.py
"""A thin wrapper around APScheduler (spec §7's "Scheduled agents": "any
task ... can be registered ... via APScheduler"; spec §18: "Scheduled
health scan (APScheduler, e.g. every 5 min) writes health history to
Postgres").

`Scheduler` wraps APScheduler's `AsyncIOScheduler`, so jobs run as coroutines
ON THE APPLICATION'S EVENT LOOP. Jobs are registered at import time, but the
scheduler binds to a loop only in `start()`, which `praxis.api.main`'s lifespan
calls from inside the running uvicorn loop.

It previously wrapped `BackgroundScheduler` with each job bridging to a fresh
`asyncio.run(...)` in a worker thread. That created a new event loop per run, and
any long-lived object first built inside one (the orchestrator singleton and its
database pool) stayed bound to a loop that was then closed: request handlers that
later reused it failed with "Event loop is closed". One loop removes that class of
bug.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from apscheduler.job import Job
from apscheduler.schedulers.asyncio import AsyncIOScheduler


class Scheduler:
    """Registers and runs interval jobs on the running event loop (one instance per
    process; built at import, started by the application's lifespan)."""

    def __init__(self) -> None:
        self._scheduler = AsyncIOScheduler()

    def add_interval_job(
        self, func: Callable[[], Any], seconds: int, *, job_id: str | None = None
    ) -> Job:
        """Registers `func` (a zero-arg coroutine function, or a plain callable) to
        run every `seconds` seconds on the event loop. Returns the real APScheduler `Job` -
        callers/tests can inspect it directly (`job.trigger`,
        `job.next_run_time`) rather than this wrapper re-exposing every
        APScheduler detail itself."""
        return self._scheduler.add_job(
            func, "interval", seconds=seconds, id=job_id, max_instances=1, coalesce=True
        )

    def get_jobs(self) -> list[Job]:
        return self._scheduler.get_jobs()

    def start(self) -> None:
        if not self._scheduler.running:
            self._scheduler.start()

    def shutdown(self, *, wait: bool = False) -> None:
        if self._scheduler.running:
            self._scheduler.shutdown(wait=wait)

    @property
    def running(self) -> bool:
        return self._scheduler.running

