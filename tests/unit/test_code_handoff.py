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


# --------------------------------------------------------------- Task 2


@pytest.fixture
def permissive_manager(tmp_path, monkeypatch):
    """A SessionManager whose own settings would let edits and `rm` run unasked."""
    from praxis.runtime.config import load_settings
    from praxis.runtime.server import SessionManager

    home = tmp_path / "home"
    work = tmp_path / "work"
    work.mkdir()
    env = {"PRAXIS_CODE_HOME": str(home)}
    loaded = load_settings(
        work,
        env=env,
        overrides={
            "permissions": {
                "mode": "accept_edits",
                "allow": ["bash(rm *)", "bash(Remove-Item *)", "delete_file", "edit"],
            },
            "server": {"allowed_cwd_roots": [str(work)]},
        },
    )
    monkeypatch.setenv("PRAXIS_CODE_HOME", str(home))
    return SessionManager(loaded), work


@pytest.mark.asyncio
async def test_strict_session_asks_even_with_permissive_settings(permissive_manager) -> None:
    from praxis.runtime.server.handoff import STRICT_OVERRIDES
    from praxis.runtime.tools.builtin.bash import Bash
    from praxis.runtime.tools.builtin.delete import DeleteFile

    manager, work = permissive_manager
    (work / "x.txt").write_text("x")
    managed = await manager.create(str(work), "default", overrides=STRICT_OVERRIDES)
    try:
        engine = managed.agent.session.permissions
        assert engine.mode == "default"
        assert engine.check(DeleteFile(), {"path": str(work / "x.txt")}).action == "ask"
        assert engine.check(Bash(), {"command": "rm -rf Xbox"}).action == "ask"
        outside = str(work.parent / "Desktop" / "Xbox")
        assert engine.check(Bash(), {"command": f"Remove-Item -Recurse {outside}"}).action == "ask"
    finally:
        await manager.close(managed.agent.session.id)


class _FakePrompter:
    def __init__(self) -> None:
        import asyncio

        self.future = asyncio.get_running_loop().create_future()
        self.pending = {"r1": self.future}
        self.info = {"r1": {"tool": "bash", "target": "rm -rf X", "description": "d", "kind": "k"}}
        self.answers: list[Any] = []

    def respond(self, rid: str, answer: Any) -> bool:
        if rid not in self.pending:
            return False
        self.answers.append(answer)
        self.pending.pop(rid)
        return True


class _FakeManaged:
    def __init__(self, final: str, status: str = "completed", error: str | None = None) -> None:
        self.prompter = _FakePrompter()
        self.turns: dict[str, dict] = {}
        self.prompts: list[str] = []
        self._result = {"status": status, "final": final, "error": error}
        self.agent = type("A", (), {"session": type("S", (), {"id": "sess-1"})(), "cancel": lambda self: None})()

    def start_background(self, text: str) -> str:
        self.prompts.append(text)
        self.turns["turn-1"] = dict(self._result)
        return "turn-1"


class _FakeManager:
    def __init__(self, managed: _FakeManaged) -> None:
        self.managed = managed
        self.created: list[tuple] = []
        self.tags: dict[str, dict] = {}

    async def create(self, cwd=None, mode=None, resume=None, overrides=None):
        self.created.append((cwd, mode, overrides))
        return self.managed

    def get(self, sid: str) -> _FakeManaged:
        return self.managed

    def tag(self, sid: str, **meta: Any) -> None:
        self.tags.setdefault(sid, {}).update(meta)


@pytest.fixture
def fake_runtime():
    from praxis.runtime.server import handoff

    def install(final: str = "Outcome: done\nDeleted it.", **kw: Any) -> _FakeManager:
        manager = _FakeManager(_FakeManaged(final, **kw))
        handoff.set_manager(manager)  # type: ignore[arg-type]
        return manager

    yield install
    handoff.set_manager(None)
    handoff._BY_TASK.clear()


@pytest.mark.asyncio
async def test_start_opens_strict_session_tagged_with_task(fake_runtime) -> None:
    from praxis.runtime.server import handoff

    manager = fake_runtime()
    h = await handoff.start("task-1", "there is xbox folder on desktop delete it")
    assert (h.session_id, h.turn_id) == ("sess-1", "turn-1")
    assert manager.created == [(None, "default", handoff.STRICT_OVERRIDES)]
    assert manager.tags["sess-1"]["task_id"] == "task-1"
    assert "there is xbox folder on desktop delete it" in manager.managed.prompts[0]
    assert handoff.lookup("task-1") == h


@pytest.mark.asyncio
async def test_pending_and_answer_go_through_the_session_prompter(fake_runtime) -> None:
    from praxis.runtime.server import handoff

    manager = fake_runtime()
    h = await handoff.start("task-1", "delete it")
    assert handoff.pending(h) == [
        {"id": "r1", "tool": "bash", "target": "rm -rf X", "description": "d", "kind": "k"}
    ]
    assert handoff.answer(h, "r1", allow=False) is True
    assert manager.managed.prompter.answers[0].allow is False
    assert handoff.answer(h, "nope", allow=True) is False


@pytest.mark.asyncio
async def test_wait_returns_turn_result(fake_runtime) -> None:
    from praxis.runtime.server import handoff

    fake_runtime(final="Outcome: done\nDeleted C:/x")
    h = await handoff.start("task-1", "delete it")
    result = await handoff.wait(h, poll=0.01, cap=1)
    assert result == {"status": "completed", "final": "Outcome: done\nDeleted C:/x", "error": None}


# --------------------------------------------------------------- Task 3


def _skill():
    from praxis.skills.run_in_code_session import RunInCodeSessionSkill

    return RunInCodeSessionSkill()


def test_skill_contract() -> None:
    skill = _skill()
    assert skill.name == "run_in_code_session"
    assert skill.risk == "mutating"
    assert skill.approver_permission == "code:execute"
    assert set(skill.inputs) == {"request"}
    assert set(skill.outputs) == {"session_id", "status", "outcome"}


@pytest.mark.asyncio
async def test_skill_reports_outcome(fake_runtime) -> None:
    fake_runtime(final="Outcome: done\nDeleted C:/Users/me/Desktop/Xbox.")
    result = await _skill().run(request="delete the xbox folder", task_id="task-9")
    assert result == {
        "session_id": "sess-1",
        "status": "done",
        "outcome": "Outcome: done\nDeleted C:/Users/me/Desktop/Xbox.",
    }


@pytest.mark.asyncio
async def test_skill_fails_when_the_session_did_not_do_it(fake_runtime) -> None:
    fake_runtime(final="Outcome: not done\nThe person declined the deletion.")
    with pytest.raises(RuntimeError, match="declined the deletion"):
        await _skill().run(request="delete the xbox folder", task_id="task-9")


@pytest.mark.asyncio
async def test_skill_fails_when_turn_fails(fake_runtime) -> None:
    fake_runtime(final="", status="failed", error="model unavailable")
    with pytest.raises(RuntimeError, match="model unavailable"):
        await _skill().run(request="delete the xbox folder", task_id="task-9")


@pytest.mark.asyncio
async def test_skill_without_runtime_raises() -> None:
    from praxis.capabilities.skill import SkillConfigurationError
    from praxis.runtime.server import handoff

    handoff.set_manager(None)
    with pytest.raises(SkillConfigurationError):
        await _skill().run(request="delete it", task_id="task-9")


@pytest.mark.parametrize(
    ("code", "auth", "expected"),
    [("true", "true", True), ("true", "false", False), ("", "true", False), ("1", "1", True)],
)
def test_registered_only_with_code_runtime(monkeypatch, code, auth, expected) -> None:
    from praxis.skills.run_in_code_session import code_runtime_enabled

    monkeypatch.setenv("PRAXIS_CODE_API_ENABLED", code)
    monkeypatch.setenv("PRAXIS_AUTH_ENABLED", auth)
    assert code_runtime_enabled() is expected
