"""The capability (skill) catalogue."""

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


class SkillRecord(Base):
    """The relational skills catalogue (spec §9).

    **Phase 16** widens this well past the original five columns, so a
    skill carries the full manifest metadata Prompt §7 requires
    (version, owner, permissions, supported connectors, budget, model
    requirements, test cases, health, dependencies, audit trail) and can
    be published as an *immutable version* that requires approval before
    activation - hence `(name, version)` uniqueness rather than `name`
    alone, plus the `status` lifecycle
    (`pending_approval` -> `active` -> `deprecated` | `revoked`).
    """

    __tablename__ = "skills"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True, default=DEFAULT_TENANT_ID)
    name: Mapped[str] = mapped_column(String(256), index=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    status: Mapped[str] = mapped_column(String(32), default="active", index=True)
    risk: Mapped[str] = mapped_column(String(16))  # "read_only" | "mutating"
    synthesized: Mapped[bool] = mapped_column(Boolean, default=False)
    inputs_schema: Mapped[dict] = mapped_column(JSON, default=dict)
    outputs_schema: Mapped[dict] = mapped_column(JSON, default=dict)
    # Phase 16 manifest metadata (Prompt §7's required field list).
    owner: Mapped[str] = mapped_column(String(256), default="")
    description: Mapped[str] = mapped_column(Text, default="")
    required_permissions: Mapped[list] = mapped_column(JSON, default=list)
    supported_connectors: Mapped[list] = mapped_column(JSON, default=list)
    dependencies: Mapped[list] = mapped_column(JSON, default=list)
    model_requirements: Mapped[dict] = mapped_column(JSON, default=dict)
    execution_budget: Mapped[dict] = mapped_column(JSON, default=dict)
    test_cases: Mapped[list] = mapped_column(JSON, default=list)
    code_hash: Mapped[str] = mapped_column(String(64), default="")
    # The capability's own source, stored inert.
    #
    # For a declarative procedure this is its SKILL.md, and it is the
    # only copy - one submitted over the API has no file behind it. It
    # is also what approval re-compiles from, so the published
    # capability is built from exactly the bytes that were reviewed
    # rather than from an object someone kept in memory.
    definition: Mapped[str] = mapped_column(Text, default="")
    source_path: Mapped[str] = mapped_column(String(512), default="")
    approved_by_user_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    health_status: Mapped[str] = mapped_column(String(32), default="unknown")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
