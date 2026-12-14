"""Task worker: consumes the PgQueuer task queue and drives each task.

PgQueuer's `QueueManager` does the queue work: exclusive claims
(`SKIP LOCKED`), LISTEN/NOTIFY wake-ups, a heartbeat per running job,
re-pick of a job whose worker stopped heartbeating, and (through
`DatabaseRetryEntrypointExecutor`) re-queueing a failed job with capped
exponential backoff until its attempts run out. A job that exhausts its
attempts is held with status `failed` for an operator (`pgq failed`,
`pgq requeue`).

What stays here is Praxis's part of the contract:

- a redelivered task that already finished, was cancelled, or is parked
  awaiting approval/clarification is acknowledged without being re-driven;
- the task runs as the submitter's principal carried in the job;
- when the last attempt fails, the task row is marked failed so the API
  reports it, not just the queue;
- deliveries lost to a dead worker count as attempts, so a task that
  crashes its worker is not redelivered forever (PgQueuer's own
  `attempts` counts only explicit retries).
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable
from datetime import timedelta

import asyncpg
import structlog
from pgqueuer import (
    AsyncpgDriver,
    DatabaseRetryEntrypointExecutor,
    Job,
    Queries,
    QueueManager,
)
from pgqueuer.core.executors import EntrypointExecutorParameters
from sqlalchemy import text

from praxis.core.interfaces import RelationalStore
from praxis.observability.metrics import (
    QUEUE_CLAIMED,
    QUEUE_COMPLETED,
    QUEUE_FAILED,
    QUEUE_RETRIED,
    metrics,
)
from praxis.orchestration.task_queue import TASK_ENTRYPOINT, TaskJob
from praxis.persistence.models import Task
from praxis.security.principal import Principal

_logger = structlog.get_logger(__name__)

# Statuses from which driving the task is correct. Anything else is either
# finished (`completed`/`failed`/`cancelled`) or waiting on a person
# (`awaiting_*`), and is resumed through its own API route, not re-run.
_DRIVABLE = frozenset({"pending", "planning", "running"})

TaskRunner = Callable[[str, Principal], Awaitable[object]]


class Worker:
    def __init__(
        self,
        store: RelationalStore,
        runner: TaskRunner,
        *,
        dsn: str,
        max_attempts: int = 3,
        concurrency: int = 4,
        heartbeat_timeout_seconds: float = 60.0,
        poll_interval_seconds: float = 1.0,
        retry_base_seconds: float = 5.0,
        retry_max_seconds: float = 300.0,
    ) -> None:
        if max_attempts < 1 or concurrency < 1:
            raise ValueError("max_attempts and concurrency must be >= 1")
        self._store = store
        self._runner = runner
        self._dsn = dsn
        self.max_attempts = max_attempts
        self.concurrency = concurrency
        self._heartbeat_timeout = timedelta(seconds=heartbeat_timeout_seconds)
        self._poll = timedelta(seconds=poll_interval_seconds)
        self._retry_base = timedelta(seconds=retry_base_seconds)
        self._retry_max = timedelta(seconds=retry_max_seconds)
        self.worker_id: str | None = None

    async def run(self, stop: asyncio.Event) -> None:
        """Consumes jobs until `stop` is set; running jobs finish first."""
        connection = await asyncpg.connect(self._dsn)
        try:
            manager = QueueManager(Queries(AsyncpgDriver(connection)))
            if not await manager.queries.schema_is_installed():
                raise RuntimeError(
                    "the PgQueuer schema is missing: run `praxis db upgrade` "
                    "(Liquibase changeset 0011-pgqueuer-schema)"
                )
            self.worker_id = str(manager.queue_manager_id)
            self._register(manager)
            watcher = asyncio.create_task(self._forward_stop(stop, manager))
            try:
                await manager.run(
                    dequeue_timeout=self._poll,
                    batch_size=self.concurrency,
                    max_concurrent_tasks=self.concurrency,
                    heartbeat_timeout=self._heartbeat_timeout,
                )
            finally:
                watcher.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await watcher
        finally:
            await connection.close()

    def _register(self, manager: QueueManager) -> None:
        # DatabaseRetryEntrypointExecutor counts *retries*: it lets a job
        # fail `max_attempts` times before the failure becomes terminal,
        # i.e. runs it max_attempts + 1 times. Praxis's setting is total
        # attempts, hence the -1.
        retries = self.max_attempts - 1

        def executor(parameters: EntrypointExecutorParameters) -> DatabaseRetryEntrypointExecutor:
            return DatabaseRetryEntrypointExecutor(
                parameters=parameters,
                max_attempts=retries,
                initial_delay=self._retry_base,
                max_delay=self._retry_max,
            )

        manager.entrypoint(
            TASK_ENTRYPOINT,
            concurrency_limit=self.concurrency,
            on_failure="hold",
            executor_factory=executor,
        )(self.process)

    async def process(self, job: Job) -> None:
        """Runs one claimed job. Raising hands the failure to PgQueuer's retry."""
        task = TaskJob.from_payload(job.payload)
        attempt = job.attempts + await self._picks_since_queued(int(job.id))
        log = _logger.bind(task_id=task.task_id, job_id=int(job.id), attempt=attempt)
        status = await self._task_status(task.task_id)
        if status not in _DRIVABLE:
            log.info("queue_skip_not_drivable", status=status)
            metrics.increment(QUEUE_COMPLETED)
            return
        if attempt > self.max_attempts:
            # Earlier deliveries were lost with their workers (crash, OOM
            # kill) and already used the budget: stop redelivering it.
            log.error("queue_task_failed", error="worker lost", final=True)
            metrics.increment(QUEUE_FAILED)
            await self._mark_task_failed(
                task.task_id,
                "the worker running this task stopped responding and "
                f"attempts were exhausted ({self.max_attempts})",
            )
            return

        metrics.increment(QUEUE_CLAIMED)
        try:
            await self._runner(task.task_id, task.principal)
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
            if attempt >= self.max_attempts:
                log.error("queue_task_failed", error=error, final=True)
                metrics.increment(QUEUE_FAILED)
                await self._mark_task_failed(task.task_id, error)
            else:
                log.warning("queue_task_retrying", error=error)
                metrics.increment(QUEUE_RETRIED)
            raise
        metrics.increment(QUEUE_COMPLETED)

    # -- internals ---------------------------------------------------- #

    async def _picks_since_queued(self, job_id: int) -> int:
        """Deliveries of this job since it was last queued, this one included.

        PgQueuer counts only explicit retries in `attempts`; re-picking a
        job whose worker died does not. Its job log does record every pick,
        in the same statement that claims the job, so picks after the latest
        `queued` entry (enqueue, retry or `pgq requeue`) is exact: 1 for a
        normal delivery, more when earlier workers died holding it.
        """
        async with self._store.session() as session:
            picks = await session.scalar(
                text(
                    "SELECT count(*) FROM pgqueuer_log WHERE job_id = :job AND status = 'picked' "
                    "AND id > COALESCE((SELECT max(id) FROM pgqueuer_log "
                    "WHERE job_id = :job AND status = 'queued'), 0)"
                ),
                {"job": job_id},
            )
        return max(1, int(picks or 0))

    @staticmethod
    async def _forward_stop(stop: asyncio.Event, manager: QueueManager) -> None:
        await stop.wait()
        manager.shutdown.set()

    async def _task_status(self, task_id: str) -> str | None:
        async with self._store.session() as session:
            task = await session.get(Task, task_id)
            return None if task is None else task.status

    async def _mark_task_failed(self, task_id: str, message: str) -> None:
        async with self._store.session() as session:
            task = await session.get(Task, task_id)
            if task is not None and task.status in _DRIVABLE:
                task.status = "failed"
                task.result = {"error": message}
                await session.commit()
