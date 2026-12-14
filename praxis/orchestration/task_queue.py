"""Durable task queue on PostgreSQL, using PgQueuer (ARCHITECTURE.md section 7).

PgQueuer owns the queue mechanics this module used to hand-roll: claiming
with `FOR UPDATE SKIP LOCKED`, LISTEN/NOTIFY wake-ups instead of polling,
per-job heartbeats with re-pick of jobs whose worker went silent,
database-level retries with capped exponential backoff, de-duplication
keys, a job log, and operator tooling (`pgq failed`, `pgq requeue`,
`pgq stale`, `pgq dashboard`). Its schema is installed by Liquibase
(`0011-pgqueuer-schema.sql`), not at runtime.

Why Postgres and not Kafka/SQS: Praxis peaks at a few tasks per second
and the queue adds nothing to operate.

Delivery is **at-least-once**. A redelivered task is safe because
read-only steps are repeatable and every mutating step is gated by an
approval bound to the exact action, so a re-run cannot silently repeat a
state change. The worker also skips tasks that already finished.

This module is the producer side; `praxis.orchestration.worker` consumes.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from pgqueuer import AsyncpgDriver, Queries
from sqlalchemy import text

from praxis.core.interfaces import RelationalStore
from praxis.security.principal import Principal

# The one PgQueuer entrypoint Praxis uses. Also written by the data
# migration in 0012-retire-task-queue.sql; keep the two in step.
TASK_ENTRYPOINT = "praxis.task"


def principal_to_json(principal: Principal) -> dict[str, Any]:
    return {
        "tenant_id": principal.tenant_id,
        "user_id": principal.user_id,
        "email": principal.email,
        "roles": list(principal.roles),
        "scopes": None if principal.scopes is None else list(principal.scopes),
        "api_key_id": principal.api_key_id,
        "is_system": principal.is_system,
    }


def principal_from_json(raw: dict[str, Any]) -> Principal:
    scopes = raw.get("scopes")
    return Principal(
        tenant_id=raw["tenant_id"],
        user_id=raw.get("user_id"),
        email=raw.get("email", ""),
        roles=tuple(raw.get("roles") or ()),
        scopes=None if scopes is None else tuple(scopes),
        api_key_id=raw.get("api_key_id"),
        is_system=bool(raw.get("is_system", False)),
    )


@dataclass(frozen=True)
class TaskJob:
    """What a queued job carries: the task, and who submitted it.

    `principal` is the submitter's identity, so the worker authorizes the
    run as that user and not as an all-powerful system principal.
    """

    task_id: str
    principal: Principal

    def to_payload(self) -> bytes:
        return json.dumps(
            {"task_id": self.task_id, "principal": principal_to_json(self.principal)}
        ).encode("utf-8")

    @classmethod
    def from_payload(cls, payload: bytes | None) -> TaskJob:
        if not payload:
            raise ValueError("queued job has no payload")
        raw = json.loads(payload)
        return cls(task_id=raw["task_id"], principal=principal_from_json(raw["principal"]))


def asyncpg_dsn(database_url: str) -> str:
    """The SQLAlchemy URL (`postgresql+asyncpg://...`) as a plain asyncpg DSN."""
    scheme, sep, rest = database_url.partition("://")
    if not sep:
        raise ValueError("database_url must look like postgresql+asyncpg://user@host/db")
    return f"{scheme.split('+', 1)[0]}://{rest}"


class TaskQueue:
    def __init__(self, store: RelationalStore) -> None:
        self._store = store

    async def enqueue(self, task_id: str, *, principal: Principal) -> bool:
        """Queues the task; False if it is already queued or running.

        The task id is the PgQueuer dedupe key, so enqueueing twice while
        the first job is pending is a no-op (`on_conflict="skip"`). The
        insert runs on the raw asyncpg connection behind a SQLAlchemy
        session, inside that session's transaction and connection pool.
        """
        job = TaskJob(task_id=task_id, principal=principal)
        async with self._store.session() as session:
            await session.execute(text("SELECT 1"))  # opens the transaction
            connection = await session.connection()
            raw = await connection.get_raw_connection()
            ids = await Queries(AsyncpgDriver(raw.driver_connection)).enqueue(
                TASK_ENTRYPOINT, job.to_payload(), dedupe_key=task_id, on_conflict="skip"
            )
            await session.commit()
        return ids[0] is not None

    async def depth(self) -> dict[str, int]:
        """Jobs per status for the task entrypoint (`queued`, `picked`, `failed`)."""
        async with self._store.session() as session:
            rows = (
                await session.execute(
                    text(
                        "SELECT status::text AS status, count(*) AS n FROM pgqueuer "
                        "WHERE entrypoint = :ep GROUP BY 1"
                    ),
                    {"ep": TASK_ENTRYPOINT},
                )
            ).all()
        return {r.status: r.n for r in rows}
