"""Tenants, users, API keys, the audit log and approval records."""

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


class Tenant(Base):
    """An isolation boundary (spec §20/Prompt §11's "multi-tenancy, tenant
    data isolation"). Every tenant-scoped table below carries a
    `tenant_id` FK-by-convention to this table's `id`."""

    __tablename__ = "tenants"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    slug: Mapped[str] = mapped_column(String(128), unique=True)
    name: Mapped[str] = mapped_column(String(256))
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    settings: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class User(Base):
    """A principal that can act inside exactly one tenant.

    `roles` is a JSON list of role names resolved against
    `praxis.security.policy.ROLE_PERMISSIONS` - roles are the RBAC half;
    the tenant match on each resource is the ABAC half (see
    `praxis.security.policy.PolicyEngine`).
    """

    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True, default=DEFAULT_TENANT_ID)
    email: Mapped[str] = mapped_column(String(320), index=True)
    display_name: Mapped[str] = mapped_column(String(256), default="")
    roles: Mapped[list] = mapped_column(JSON, default=list)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class ApiKey(Base):
    """A credential binding an inbound request to a `User` (and therefore
    a tenant). Only the SHA-256 hash of the key is ever stored - the
    plaintext is shown exactly once, at creation
    (`praxis.security.api_key.generate_api_key`).

    `scopes` optionally *narrows* the owning user's permissions for calls
    made with this key (never widens them - see
    `PolicyEngine.authorize`), which is what makes a
    read-only/CI-scoped key meaningful.
    """

    __tablename__ = "api_keys"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True, default=DEFAULT_TENANT_ID)
    user_id: Mapped[str] = mapped_column(String(36), index=True)
    name: Mapped[str] = mapped_column(String(256), default="")
    key_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    scopes: Mapped[list | None] = mapped_column(JSON, nullable=True, default=None)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class AuditLog(Base):
    """An append-only record of every authorization decision and every
    mutating action (Prompt §9's "audit log", §8's "audit origin, code
    hash, test evidence, approver, and version").

    Deliberately stores *what was decided and why*, never model
    chain-of-thought or raw sensitive payloads - `detail` is redacted
    through `praxis.security.redaction.redact` before it is written.
    """

    __tablename__ = "audit_log"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True, default=DEFAULT_TENANT_ID)
    actor_user_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    action: Mapped[str] = mapped_column(String(128), index=True)
    resource_type: Mapped[str] = mapped_column(String(64), default="")
    resource_id: Mapped[str | None] = mapped_column(String(256), nullable=True, index=True)
    decision: Mapped[str] = mapped_column(String(32), default="allowed")
    reason: Mapped[str] = mapped_column(Text, default="")
    detail: Mapped[dict] = mapped_column(JSON, default=dict)
    correlation_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, index=True
    )


class ApprovalRecord(Base):
    """A durable, identity-bound record of one human approval decision
    (Prompt §8: "Approval records must bind approver, tenant, exact
    action/arguments, expiry, and idempotency key").

    `action_hash` is a SHA-256 over the exact `(skill_name, resolved
    args)` the operator was shown - re-checked at resume time, so an
    approval can never be replayed against *different* arguments than
    the ones a human actually saw (`praxis.security.approval`).
    """

    __tablename__ = "approval_records"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True, default=DEFAULT_TENANT_ID)
    task_id: Mapped[str] = mapped_column(String(36), index=True)
    step_index: Mapped[int] = mapped_column(Integer, default=0)
    action: Mapped[str] = mapped_column(String(256), default="")
    action_hash: Mapped[str] = mapped_column(String(64), index=True)
    idempotency_key: Mapped[str] = mapped_column(String(128), unique=True, index=True)
    approver_user_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    approved: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=None)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
