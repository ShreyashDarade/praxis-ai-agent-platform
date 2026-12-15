"""Typed agent memory entries."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    JSON,
    DateTime,
    Float,
    String,
)
from sqlalchemy.orm import Mapped, mapped_column

# The one tenant every pre-Phase-12 row is backfilled into, and the one
# an auth-disabled deployment operates as. A fixed, well-known UUID (not
# randomly generated at migration time) so application code, migrations,
# and tests can all refer to the same tenant without a lookup.
from praxis.persistence.models.base import DEFAULT_TENANT_ID, Base, new_uuid, utc_now


class MemoryEntry(Base):
    """One typed, scoped memory (Phase 20, Prompt §5).

    Scope is stored as four nullable columns rather than one opaque
    blob so it can be *queried* - `praxis.memory.memory_types`
    turns each into a SQL predicate, which is what makes isolation
    between users/workspaces/agents real rather than advisory.

    `superseded_by` is what makes correction auditable: updating a
    memory writes a new row and points the old one at it, so the
    previous belief stays on record instead of being overwritten.
    """

    __tablename__ = "memory_entries"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True, default=DEFAULT_TENANT_ID)
    user_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    workspace_id: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    agent_name: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    kind: Mapped[str] = mapped_column(String(32), index=True)
    key: Mapped[str] = mapped_column(String(512), index=True)
    value: Mapped[dict] = mapped_column(JSON, default=dict)
    source: Mapped[str] = mapped_column(String(32), default="agent_inferred")
    confidence: Mapped[float] = mapped_column(Float, default=1.0)
    detail: Mapped[dict] = mapped_column(JSON, default=dict)
    superseded_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, index=True
    )

