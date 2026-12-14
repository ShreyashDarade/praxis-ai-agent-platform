"""Tasks, their LangGraph checkpoints and the durable task queue."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    JSON,
    DateTime,
    Integer,
    LargeBinary,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column

# The one tenant every pre-Phase-12 row is backfilled into, and the one
# an auth-disabled deployment operates as. A fixed, well-known UUID (not
# randomly generated at migration time) so application code, migrations,
# and tests can all refer to the same tenant without a lookup.
from praxis.persistence.models.base import DEFAULT_TENANT_ID, Base, new_uuid, utc_now


class Task(Base):
    """A task moving through the Orchestrator (Phase 5, spec §3/§7/§8/§9/§14).

    `status` stays a plain string column (no DB-level enum, matching the
    rest of this schema's style) but its value set is now:
    `pending` (row created, not yet planned) -> `planning` (Planner is
    decomposing the intent) -> `running` (executing the plan) ->
    `awaiting_approval` | `awaiting_clarification` (paused on a
    `PendingInput`, see `praxis.orchestration.risk_policy.PendingInput`) ->
    `completed` | `failed` (terminal).

    `checklist` is the materialized plan (spec §7's "every step becomes
    a visible checklist item"): a list of
    `{"content": str, "status": "pending"|"in_progress"|"completed"|"skipped",
    "reason": str | None}` dicts, one per `PlanStep`, mutated (via
    reassignment, never in-place - see `Orchestrator._mark_item`) by the
    Orchestrator as execution proceeds - this is what `GET /tasks/{id}`
    (§14) renders as real progress, never a heuristic percentage. A
    mutating step's item also transiently reads `"awaiting_approval"`
    while the task itself is paused on it, mirroring the task-level
    status below (`Orchestrator._process_level`).

    `pending_input` is `None` except while the task is paused, in which
    case it holds the `PendingInput` this task is waiting on, serialized
    as `{"kind": "approval"|"clarification", "detail": str,
    "options": list[str] | None}`.

    `result` is `None` until the task reaches a terminal status, then
    holds the final delivered output (a short structured summary of what
    happened plus each step's output for `completed`, or a clear failure
    message for `failed`).
    """

    __tablename__ = "tasks"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True, default=DEFAULT_TENANT_ID)
    created_by_user_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    correlation_id: Mapped[str] = mapped_column(String(36), default=new_uuid)
    intent_text: Mapped[str] = mapped_column(Text)
    # The conversation turn that produced this task, when it came
    # from chat rather than a standalone `POST /intent`. Nullable so
    # every existing caller is unchanged.
    conversation_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    # Which connector this task runs against, persisted rather than
    # held in the starting process's memory - a task resumed after a
    # restart must reach the same data source, not lose it.
    connector_name: Mapped[str | None] = mapped_column(String(256), nullable=True)
    status: Mapped[str] = mapped_column(String(32), default="pending")
    # Phase 13: which execution mode this task runs under
    # (`praxis.capabilities.execution_mode.ExecutionMode`) - `execute` is the
    # historical behavior and stays the default.
    mode: Mapped[str] = mapped_column(String(16), default="execute")
    # Phase 21: the materialized plan (list of
    # `{skill_name, args, depends_on}`). Durable task data, not
    # ephemeral execution state - which is why it lives here rather
    # than in the LangGraph checkpoint. Resuming a task in a fresh
    # process needs the plan to rebuild the same graph; the
    # checkpoint then supplies how far it got.
    plan: Mapped[list] = mapped_column(JSON, default=list)
    checklist: Mapped[list] = mapped_column(JSON, default=list)
    pending_input: Mapped[dict | None] = mapped_column(JSON, nullable=True, default=None)
    result: Mapped[dict | None] = mapped_column(JSON, nullable=True, default=None)
    # The evidence ledger (`praxis.orchestration.harness.Ledger`): every attempt,
    # each step as a claim with a verdict and evidence, the computed
    # justification for each retry, and the blocker if the harness
    # stopped. History, like `plan`, not execution state - which is why
    # it is a column and not part of the pruned checkpoint.
    ledger: Mapped[dict | None] = mapped_column(JSON, nullable=True, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now
    )


class LangGraphCheckpoint(Base):
    """One LangGraph state snapshot (Phase 21).

    Written by `praxis.orchestration.checkpoint.PraxisCheckpointSaver`, which
    implements LangGraph's `BaseCheckpointSaver` over this table
    rather than using its official `AsyncPostgresSaver` - that one
    requires `psycopg`, whose async mode cannot run on Windows'
    ProactorEventLoop. Implementing the library's own extension point
    keeps one driver and one connection pool.

    Retaining every snapshot (rather than upserting one row per task,
    as the previous hand-rolled checkpointer did) is what makes
    time-travel and replay possible: `seq` orders them, because
    checkpoint ids are UUIDs and are not lexically time-ordered.
    """

    __tablename__ = "langgraph_checkpoints"

    seq: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True, default=DEFAULT_TENANT_ID)
    thread_id: Mapped[str] = mapped_column(String(128), index=True)
    checkpoint_ns: Mapped[str] = mapped_column(String(256), default="")
    checkpoint_id: Mapped[str] = mapped_column(String(128), index=True)
    parent_checkpoint_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    checkpoint: Mapped[bytes] = mapped_column(LargeBinary)
    checkpoint_type: Mapped[str] = mapped_column(String(64), default="json")
    checkpoint_metadata: Mapped[bytes] = mapped_column(LargeBinary)
    metadata_type: Mapped[str] = mapped_column(String(64), default="json")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class LangGraphWrite(Base):
    """Pending channel writes for a partially-completed superstep.

    What lets an interrupted step resume without discarding the work
    its siblings already finished in the same superstep.
    """

    __tablename__ = "langgraph_writes"

    seq: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True, default=DEFAULT_TENANT_ID)
    thread_id: Mapped[str] = mapped_column(String(128), index=True)
    checkpoint_ns: Mapped[str] = mapped_column(String(256), default="")
    checkpoint_id: Mapped[str] = mapped_column(String(128), index=True)
    task_id: Mapped[str] = mapped_column(String(128))
    task_path: Mapped[str] = mapped_column(String(256), default="")
    idx: Mapped[int] = mapped_column(Integer, default=0)
    channel: Mapped[str] = mapped_column(String(256))
    value: Mapped[bytes] = mapped_column(LargeBinary)
    value_type: Mapped[str] = mapped_column(String(64), default="json")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
