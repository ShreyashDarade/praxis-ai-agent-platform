"""Health history and saved dashboards."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    JSON,
    Boolean,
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


class HealthRecord(Base):
    __tablename__ = "health_history"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    component: Mapped[str] = mapped_column(String(128))
    healthy: Mapped[bool] = mapped_column(Boolean)
    detail: Mapped[str] = mapped_column(Text, default="")
    checked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class DashboardRecord(Base):
    """A saved dashboard (Phase 15, Prompt §2's "save the dashboard
    configuration and allow scheduled refreshes").

    The whole dashboard is stored as one validated `spec` JSON document
    (`praxis.analytics.dashboard.DashboardSpec`) rather than being
    shredded across panel/filter/encoding tables. That is deliberate:
    the spec is a *document* that is always read and written whole, is
    versioned by `spec_version` so a later release can migrate it, and
    has no query pattern that would benefit from relational
    decomposition. Shredding it would buy nothing and make round-trip
    fidelity - the property that makes a dashboard exportable and
    diffable - much harder to guarantee.
    """

    __tablename__ = "dashboards"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True, default=DEFAULT_TENANT_ID)
    title: Mapped[str] = mapped_column(String(512))
    description: Mapped[str] = mapped_column(Text, default="")
    owner_user_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    spec_version: Mapped[int] = mapped_column(Integer, default=1)
    spec: Mapped[dict] = mapped_column(JSON, default=dict)
    # Scheduled-refresh wiring; `None` means this dashboard is only
    # refreshed on load or on demand.
    refresh_interval_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_refreshed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now
    )
