"""SQLAlchemy models for Praxis's relational + vector + graph store (spec §2, §9).

**Phase 12 (multi-tenancy)**: every tenant-scoped row now carries a
`tenant_id`. `DEFAULT_TENANT_ID` below is a real, always-present tenant
row (created by migration `0003`), not a sentinel meaning "no tenant" -
a single-operator deployment with `PRAXIS_AUTH_ENABLED=false` simply
runs everything inside that one tenant, so the isolation code path is
identical whether or not auth is switched on. Nothing is ever written
with a NULL tenant.

One module per domain; import models from this package."""

from praxis.persistence.models.base import (
    DEFAULT_TENANT_ID,
    DEFAULT_TENANT_SLUG,
    Base,
    new_uuid,
    utc_now,
)
from praxis.persistence.models.capabilities import CustomAgentRecord, SkillRecord
from praxis.persistence.models.conversations import Conversation, Message
from praxis.persistence.models.identity import ApiKey, ApprovalRecord, AuditLog, Tenant, User
from praxis.persistence.models.knowledge import Attachment, GraphEdge, VectorChunk
from praxis.persistence.models.memory import MemoryEntry
from praxis.persistence.models.operations import DashboardRecord, HealthRecord
from praxis.persistence.models.scheduling import DeadLetterEntry, ScheduleRecord, ScheduleRun
from praxis.persistence.models.tasks import (
    LangGraphCheckpoint,
    LangGraphWrite,
    Task,
)

__all__ = [
    "ApiKey",
    "ApprovalRecord",
    "CustomAgentRecord",
    "Attachment",
    "AuditLog",
    "Base",
    "Conversation",
    "DEFAULT_TENANT_ID",
    "DEFAULT_TENANT_SLUG",
    "DashboardRecord",
    "DeadLetterEntry",
    "GraphEdge",
    "HealthRecord",
    "LangGraphCheckpoint",
    "LangGraphWrite",
    "MemoryEntry",
    "Message",
    "ScheduleRecord",
    "ScheduleRun",
    "SkillRecord",
    "Task",
    "Tenant",
    "User",
    "VectorChunk",
    "new_uuid",
    "utc_now",
]

