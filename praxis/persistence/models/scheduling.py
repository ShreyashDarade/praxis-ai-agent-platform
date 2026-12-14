"""User schedules, their runs and the dead-letter queue."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    JSON,
    DateTime,
    Integer,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column

# The one tenant every pre-Phase-12 row is backfilled into, and the one
# an auth-disabled deployment operates as. A fixed, well-known UUID (not
# randomly generated at migration time) so application code, migrations,
# and tests can all refer to the same tenant without a lookup.
from praxis.persistence.models.base import DEFAULT_TENANT_ID, Base, new_uuid, utc_now


class ScheduleRecord(Base):
    """A user-defined recurring task (Phase 17, Prompt §9).

    Stores `intent_text` rather than a frozen plan deliberately: the
    plan is produced fresh at each fire time, because the data, the
    available skills, and the connectors may all have changed since
    the schedule was created. A frozen plan would go quietly stale.

    `principal_user_id` is a *reference*, never a stored credential -
    credentials are resolved fresh at fire time so a revoked key stops
    the schedule at its next run instead of it continuing on a stale
    copy (see `praxis.scheduling.schedules`).
    """

    __tablename__ = "schedules"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True, default=DEFAULT_TENANT_ID)
    name: Mapped[str] = mapped_column(String(256))
    intent_text: Mapped[str] = mapped_column(Text)
    principal_user_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    interval_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cron: Mapped[str | None] = mapped_column(String(128), nullable=True)
    timezone_name: Mapped[str] = mapped_column(String(64), default="UTC")
    state: Mapped[str] = mapped_column(String(32), default="active", index=True)
    overlap_policy: Mapped[str] = mapped_column(String(32), default="skip")
    missed_run_policy: Mapped[str] = mapped_column(String(32), default="run_once")
    connector_name: Mapped[str | None] = mapped_column(String(256), nullable=True)
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    next_run_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now
    )


class ScheduleRun(Base):
    """One execution of a schedule.

    `idempotency_key` is unique and derived from
    `(schedule_id, scheduled_for)`, so two workers racing on the same
    slot cannot both execute it - deduplication by construction rather
    than by locking.
    """

    __tablename__ = "schedule_runs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True, default=DEFAULT_TENANT_ID)
    schedule_id: Mapped[str] = mapped_column(String(36), index=True)
    idempotency_key: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    scheduled_for: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    task_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    status: Mapped[str] = mapped_column(String(32), default="pending")
    detail: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class DeadLetterEntry(Base):
    """Failed background work that needs a human (Phase 17, Prompt §9).

    `failures` keeps the WHOLE attempt history, not just the last
    error: "three timeouts then an auth error" is a materially
    different diagnosis from "an auth error", and only the history
    distinguishes them.
    """

    __tablename__ = "dead_letter"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True, default=DEFAULT_TENANT_ID)
    job_type: Mapped[str] = mapped_column(String(128), index=True)
    job_key: Mapped[str] = mapped_column(String(256), index=True)
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    failures: Mapped[list] = mapped_column(JSON, default=list)
    state: Mapped[str] = mapped_column(String(32), default="pending_retry", index=True)
    next_retry_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now
    )
