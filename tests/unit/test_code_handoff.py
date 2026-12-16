"""The Task -> Code hand-off: planner visibility, approver rights, the strict session, the
skill, and which stored plans may be run."""

from __future__ import annotations

from typing import Any

import pytest

from praxis.capabilities.execution_mode import ExecutionMode, visible_skills
from praxis.capabilities.skill import Skill
from praxis.security.policy import PermissionDeniedError
from praxis.security.principal import Principal


class _Skill(Skill):
    def __init__(self, name: str, risk: str, approver_permission: str | None = None) -> None:
        self.name = name
        self.risk = risk  # type: ignore[assignment]
        self.inputs = {}
        self.outputs = {}
        self.approver_permission = approver_permission

    async def run(self, **kwargs: Any) -> Any:  # pragma: no cover - never run here
        return None


READER = _Skill("read_thing", "read_only")
WRITER = _Skill("write_thing", "mutating")


# --------------------------------------------------------------- Task 1


def test_plan_only_sees_mutating_skills() -> None:
    names = {s.name for s in visible_skills([READER, WRITER], ExecutionMode.PLAN_ONLY)}
    assert names == {"read_thing", "write_thing"}


def test_read_only_hides_mutating_skills() -> None:
    names = {s.name for s in visible_skills([READER, WRITER], ExecutionMode.READ_ONLY)}
    assert names == {"read_thing"}


def test_skill_has_no_extra_approver_permission_by_default() -> None:
    assert Skill.approver_permission is None


def test_approver_needs_skill_permission() -> None:
    from praxis.orchestration.approvals import authorize_skill_approver

    operator = Principal(tenant_id="t1", user_id="u1", roles=("operator",))
    skill = _Skill("run_in_code_session", "mutating", approver_permission="code:execute")
    with pytest.raises(PermissionDeniedError):
        authorize_skill_approver(operator, skill, task_id="task-1", tenant_id="t1")


def test_admin_may_approve_code_handoff() -> None:
    from praxis.orchestration.approvals import authorize_skill_approver

    admin = Principal(tenant_id="t1", user_id="u1", roles=("admin",))
    skill = _Skill("run_in_code_session", "mutating", approver_permission="code:execute")
    authorize_skill_approver(admin, skill, task_id="task-1", tenant_id="t1")


def test_plain_skill_needs_nothing_extra() -> None:
    from praxis.orchestration.approvals import authorize_skill_approver

    operator = Principal(tenant_id="t1", user_id="u1", roles=("operator",))
    authorize_skill_approver(operator, WRITER, task_id="task-1", tenant_id="t1")
    authorize_skill_approver(operator, None, task_id="task-1", tenant_id="t1")
