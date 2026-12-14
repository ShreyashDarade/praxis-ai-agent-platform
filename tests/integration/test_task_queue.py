"""TaskQueue and Worker (PgQueuer) against a real PostgreSQL: exclusive
delivery, bounded retries and the task-row bookkeeping cannot be faked."""
import asyncio
import os
import uuid

import asyncpg
import pytest

from praxis.orchestration.task_queue import TaskJob, TaskQueue, asyncpg_dsn
from praxis.orchestration.worker import Worker
from praxis.persistence.models import Task
from praxis.security.principal import Principal

pytestmark = pytest.mark.asyncio

ALICE = Principal(
    tenant_id="t-1", user_id="alice", email="a@x.io", roles=("analyst",),
    scopes=("task:read",), api_key_id="k1",
)
DSN = asyncpg_dsn(os.environ.get("PRAXIS_TEST_DATABASE_URL", "postgresql://unset/unset"))


async def _task(store, status="pending", text="q") -> str:
    task_id = str(uuid.uuid4())
    async with store.session() as session:
        session.add(Task(id=task_id, intent_text=text, status=status))
        await session.commit()
    return task_id


async def _status(store, task_id) -> Task:
    async with store.session() as session:
        return await session.get(Task, task_id)


async def _jobs(task_id) -> list[str]:
    conn = await asyncpg.connect(DSN)
    try:
        rows = await conn.fetch(
            "SELECT status::text AS s FROM pgqueuer WHERE dedupe_key = $1", task_id
        )
    finally:
        await conn.close()
    return [r["s"] for r in rows]


async def _run_until(worker, predicate, timeout=20.0) -> None:
    stop = asyncio.Event()
    running = asyncio.create_task(worker.run(stop))
    try:
        async with asyncio.timeout(timeout):
            while not await predicate():
                await asyncio.sleep(0.1)
    finally:
        stop.set()
        await asyncio.wait_for(running, 15)


def _worker(store, runner, **kw) -> Worker:
    return Worker(store, runner, dsn=DSN, poll_interval_seconds=0.2,
                  retry_base_seconds=0.1, heartbeat_timeout_seconds=5, **kw)


async def test_enqueue_is_idempotent_while_pending(store):
    task_id = await _task(store)
    queue = TaskQueue(store)
    assert await queue.enqueue(task_id, principal=ALICE) is True
    assert await queue.enqueue(task_id, principal=ALICE) is False
    assert await _jobs(task_id) == ["queued"]
    assert (await queue.depth()) == {"queued": 1}


async def test_payload_round_trips_the_submitter_identity():
    job = TaskJob.from_payload(TaskJob("t", ALICE).to_payload())
    assert job.principal == ALICE and job.principal.is_system is False


async def test_worker_runs_as_submitter_and_skips_finished_tasks(store):
    seen = []

    async def runner(task_id, principal):
        seen.append((task_id, principal))
        async with store.session() as session:
            (await session.get(Task, task_id)).status = "completed"
            await session.commit()

    todo, finished = await _task(store), await _task(store, status="completed")
    queue = TaskQueue(store)
    await queue.enqueue(todo, principal=ALICE)
    await queue.enqueue(finished, principal=ALICE)

    async def drained():
        return not await _jobs(todo) and not await _jobs(finished)

    await _run_until(_worker(store, runner), drained)
    assert seen == [(todo, ALICE)]


async def test_failure_retries_up_to_max_attempts_then_fails_the_task(store):
    calls = []

    async def runner(task_id, principal):
        calls.append(task_id)
        raise RuntimeError("planner exploded")

    task_id = await _task(store)
    await TaskQueue(store).enqueue(task_id, principal=ALICE)

    async def failed():
        return (await _status(store, task_id)).status == "failed" and await _jobs(task_id) == [
            "failed"
        ]

    await _run_until(_worker(store, runner, max_attempts=3), failed)
    assert len(calls) == 3
    assert "planner exploded" in (await _status(store, task_id)).result["error"]


async def test_each_task_goes_to_exactly_one_of_many_concurrent_workers(store):
    calls = []

    async def runner(task_id, principal):
        calls.append(task_id)
        await asyncio.sleep(0.05)
        async with store.session() as session:
            (await session.get(Task, task_id)).status = "completed"
            await session.commit()

    ids = [await _task(store) for _ in range(8)]
    queue = TaskQueue(store)
    for task_id in ids:
        await queue.enqueue(task_id, principal=ALICE)

    stop = asyncio.Event()
    workers = [asyncio.create_task(_worker(store, runner, concurrency=2).run(stop)) for _ in range(3)]
    async with asyncio.timeout(30):
        while len(set(calls)) < len(ids) or any([await _jobs(i) for i in ids]):
            await asyncio.sleep(0.1)
    stop.set()
    await asyncio.wait_for(asyncio.gather(*workers), 15)
    assert sorted(calls) == sorted(ids)


async def test_worker_refuses_to_start_without_the_queue_schema(store):
    admin = await asyncpg.connect(DSN.rsplit("/", 1)[0] + "/postgres")
    try:
        await admin.execute("DROP DATABASE IF EXISTS praxis_no_queue")
        await admin.execute("CREATE DATABASE praxis_no_queue")
    finally:
        await admin.close()
    worker = Worker(store, lambda *_: None, dsn=DSN.rsplit("/", 1)[0] + "/praxis_no_queue")
    with pytest.raises(RuntimeError, match="PgQueuer schema is missing"):
        await worker.run(asyncio.Event())
