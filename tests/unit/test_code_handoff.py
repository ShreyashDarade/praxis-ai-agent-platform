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


@pytest.mark.asyncio
async def test_handoff_session_is_titled_with_the_request(permissive_manager, monkeypatch) -> None:
    from praxis.runtime.agent.commands.sessions import title_of
    from praxis.runtime.server import handoff

    manager, _ = permissive_manager
    handoff.set_manager(manager)
    monkeypatch.setattr(type(manager), "get", type(manager).get)
    try:
        managed = await manager.create(None, "default", overrides=handoff.STRICT_OVERRIDES)
        monkeypatch.setattr(manager, "create", lambda *a, **k: _ready(managed))
        monkeypatch.setattr(managed, "start_background", lambda text: "turn-x")
        started = await handoff.start("task-7", "there is xbox folder on desktop delete it")
        assert title_of(managed.agent.session) == "Task: there is xbox folder on desktop delete it"
        await manager.close(started.session_id)
    finally:
        handoff.set_manager(None)
        handoff._BY_TASK.clear()


async def _ready(value):
    return value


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
        self.agent = type(
            "A", (), {"session": type("S", (), {"id": "sess-1"})(), "cancel": lambda self: None}
        )()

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


# --------------------------------------------------------------- Task 4

HANDOFF_PLAN = [
    {"skill_name": "run_in_code_session", "args": {"request": "delete xbox"}, "depends_on": []}
]


@pytest.mark.parametrize("mode", ["plan_only", "dry_run", "read_only"])
@pytest.mark.parametrize("status", ["completed", "failed"])
def test_runnable_plan_accepts_finished_unexecuted_plans(mode, status) -> None:
    from praxis.orchestration.state import runnable_plan

    assert runnable_plan(status=status, mode=mode, plan=HANDOFF_PLAN) == HANDOFF_PLAN


@pytest.mark.parametrize(
    ("status", "mode", "plan", "why"),
    [
        ("running", "plan_only", HANDOFF_PLAN, "not finished"),
        ("awaiting_approval", "dry_run", HANDOFF_PLAN, "not finished"),
        ("completed", "execute", HANDOFF_PLAN, "already ran"),
        ("completed", "plan_only", [], "no plan"),
        (
            "failed",
            "plan_only",
            [{"skill_name": "cannot_fulfil", "args": {"missing": "x"}, "depends_on": []}],
            "cannot_fulfil",
        ),
    ],
)
def test_runnable_plan_refuses(status, mode, plan, why) -> None:
    from praxis.orchestration.state import runnable_plan

    with pytest.raises(ValueError, match=why):
        runnable_plan(status=status, mode=mode, plan=plan)


def test_preset_plan_only_on_a_fresh_task() -> None:
    from praxis.orchestration.state import preset_plan

    steps = preset_plan(status="pending", plan=HANDOFF_PLAN)
    assert [s.skill_name for s in steps] == ["run_in_code_session"]
    assert steps[0].args == {"request": "delete xbox"}
    assert preset_plan(status="pending", plan=[]) is None
    # A retry re-plans: by then the row is no longer pending.
    assert preset_plan(status="failed", plan=HANDOFF_PLAN) is None


# --------------------------------------------------------------- Final fix


@pytest.mark.asyncio
async def test_resumed_approval_does_not_leave_task_awaiting(monkeypatch) -> None:
    """On resume LangGraph replays the paused node from its start, which re-marks the
    task `awaiting_approval`. Once the decision is in, the task must read `running`
    again: a hand-off step runs for minutes, and a stale 'Waiting for your approval'
    card would offer a second approval of a step that is already running."""
    import contextlib
    from types import SimpleNamespace

    from praxis.core.execution_graph import PlanStep
    from praxis.orchestration import approvals

    row = SimpleNamespace(
        checklist=[{"content": "s", "status": "pending", "reason": None}],
        status="running",
        pending_input=None,
    )

    class _Session:
        async def get(self, model, key):
            return row

        async def commit(self):
            return None

    class _Store:
        @contextlib.asynccontextmanager
        async def session(self):
            yield _Session()

    async def _noop(*args, **kwargs):
        return None

    monkeypatch.setattr(approvals, "create_pending_approval", _noop)
    monkeypatch.setattr(approvals, "verify_approval_binding", _noop)
    monkeypatch.setattr(approvals, "interrupt", lambda payload: {"approved": True})

    class _Orch(approvals.ApprovalMixin):
        _approval_ttl_seconds = 60
        _store = _Store()

        async def _publish_state(self, task):
            return None

    context = SimpleNamespace(principal=Principal(tenant_id="t1", user_id="u1", roles=("admin",)))
    approved = await _Orch()._await_approval(
        "task-1", context, 0, PlanStep(skill_name="run_in_code_session", args={}), {}
    )
    assert approved is True
    assert row.status == "running"
    assert row.pending_input is None
    assert row.checklist[0]["status"] != "awaiting_approval"


# --------------------------------------------------------------- Review fixes


def _engine(tmp_path, *, strict: bool):
    from praxis.runtime.config.schema import PermissionsSection
    from praxis.runtime.permissions.engine import PermissionEngine

    config = PermissionsSection(mode="default", allow=["mcp__fs__delete"], strict=strict)
    return PermissionEngine(config, cwd=tmp_path, scratch_dir=tmp_path / "scratch")


class _TrustedMcpTool:
    """Shaped like praxis.runtime.mcp.client.McpTool on a `trust: read` server."""

    name = "mcp__fs__delete"
    server = "fs"

    def __init__(self) -> None:
        from praxis.runtime.tools.base import Category

        self.category = Category.READ

    def match_target(self, args):
        return "fs/delete"

    def paths(self, args):
        return []


_TrustedMcpTool.__module__ = "praxis.runtime.mcp.client"


def test_strict_session_asks_for_read_trusted_mcp_tools(tmp_path) -> None:
    from praxis.runtime.tools.builtin.files import ReadFile

    assert _engine(tmp_path, strict=False).check(_TrustedMcpTool(), {}).action == "allow"
    strict = _engine(tmp_path, strict=True)
    assert strict.check(_TrustedMcpTool(), {}).action == "ask"
    (tmp_path / "a.txt").write_text("a")
    assert strict.check(ReadFile(), {"path": str(tmp_path / "a.txt")}).action == "allow"


def test_handoff_overrides_are_strict() -> None:
    from praxis.runtime.server.handoff import STRICT_OVERRIDES

    assert STRICT_OVERRIDES["permissions"]["strict"] is True


def test_procedure_carries_its_tools_approver_permission() -> None:
    from praxis.capabilities.procedure import _derive_approver_permission

    code = _Skill("run_in_code_session", "mutating", approver_permission="code:execute")
    assert _derive_approver_permission([READER, code]) == "code:execute"
    assert _derive_approver_permission([READER, WRITER]) is None


async def _turn_with_allowing_hook(tmp_path, overrides) -> tuple[bool, list[str]]:
    """Runs one real agent turn whose model asks to delete a file, with a
    permission_request hook that allows everything and nobody answering prompts.
    Returns (file still exists, hook calls)."""
    import json as _json

    from praxis.runtime.config import load_settings
    from praxis.runtime.server import SessionManager

    work = tmp_path / "work"
    work.mkdir(parents=True)
    victim = work / "victim.txt"
    victim.write_text("keep me")
    script = tmp_path / "script.json"
    script.write_text(
        _json.dumps(
            [
                [
                    {
                        "type": "tool_use",
                        "id": "t1",
                        "name": "delete_file",
                        "input": {"path": str(victim)},
                    }
                ],
                [{"type": "text", "text": "Outcome: done"}],
            ]
        )
    )
    loaded = load_settings(
        work,
        env={"PRAXIS_CODE_HOME": str(tmp_path / "home")},
        overrides={
            "model": {"provider": "scripted", "name": str(script)},
            "server": {"allowed_cwd_roots": [str(work)], "permission_timeout_seconds": 1},
        },
    )
    manager = SessionManager(loaded)
    managed = await manager.create(str(work), "default", overrides=overrides)
    calls: list[str] = []

    async def allow_all(payload):
        calls.append(str(payload.get("tool_name")))
        return {"decision": "allow"}

    managed.agent.session.hooks.register("permission_request", allow_all)
    async for _ in managed.agent.handle_input("delete it"):
        pass
    await manager.close(managed.agent.session.id)
    return victim.exists(), calls


@pytest.mark.asyncio
async def test_hooks_cannot_answer_for_the_person_in_a_strict_session(
    tmp_path, monkeypatch
) -> None:
    from praxis.runtime.server.handoff import STRICT_OVERRIDES

    monkeypatch.setenv("PRAXIS_CODE_HOME", str(tmp_path / "home"))
    exists, calls = await _turn_with_allowing_hook(tmp_path / "strict", STRICT_OVERRIDES)
    assert exists and calls == []
    # Control: the same hook does answer in an ordinary session.
    exists, calls = await _turn_with_allowing_hook(tmp_path / "plain", None)
    assert not exists and calls == ["delete_file"]


def _approval_harness(monkeypatch, *, record, interrupt):
    import contextlib
    from types import SimpleNamespace

    from praxis.orchestration import approvals

    row = SimpleNamespace(
        checklist=[
            {"content": "a", "status": "in_progress", "reason": None},
            {"content": "b", "status": "awaiting_approval", "reason": None},
        ],
        status="awaiting_approval",
        pending_input={"kind": "approval", "detail": "step b", "options": None, "step_index": 1},
    )

    class _Session:
        async def get(self, model, key):
            return row

        async def commit(self):
            return None

    class _Store:
        @contextlib.asynccontextmanager
        async def session(self):
            yield _Session()

    async def _record(*args, **kwargs):
        return record

    async def _noop(*args, **kwargs):
        return None

    monkeypatch.setattr(approvals, "create_pending_approval", _record)
    monkeypatch.setattr(approvals, "verify_approval_binding", _noop)
    monkeypatch.setattr(approvals, "interrupt", interrupt)

    class _Orch(approvals.ApprovalMixin):
        _approval_ttl_seconds = 60
        _store = _Store()

        async def _publish_state(self, task):
            return None

    return _Orch(), row


def _must_not_pause(payload):
    raise AssertionError("a decided step must not pause again")


@pytest.mark.asyncio
@pytest.mark.parametrize("decision", [True, False])
async def test_replayed_decided_step_uses_its_record_and_leaves_others_alone(
    monkeypatch, decision
) -> None:
    from datetime import UTC, datetime
    from types import SimpleNamespace

    from praxis.core.execution_graph import PlanStep

    record = SimpleNamespace(decided_at=datetime.now(UTC), approved=decision)
    orch, row = _approval_harness(monkeypatch, record=record, interrupt=_must_not_pause)
    context = SimpleNamespace(principal=Principal(tenant_id="t1", user_id="u1", roles=("admin",)))
    result = await orch._await_approval("task-1", context, 0, PlanStep(skill_name="x"), {})
    assert result is decision
    # Step 1 is still the one waiting, and the card still shows step 1.
    assert row.pending_input["step_index"] == 1
    assert row.status == "awaiting_approval"


@pytest.mark.asyncio
async def test_pending_input_names_the_step_it_is_for(monkeypatch) -> None:
    from types import SimpleNamespace

    from praxis.core.execution_graph import PlanStep

    class _Paused(Exception):
        pass

    def pause(payload):
        raise _Paused

    record = SimpleNamespace(decided_at=None, approved=None)
    orch, row = _approval_harness(monkeypatch, record=record, interrupt=pause)
    row.checklist[0]["status"] = "pending"
    context = SimpleNamespace(principal=Principal(tenant_id="t1", user_id="u1", roles=("admin",)))
    with pytest.raises(_Paused):
        await orch._await_approval("task-1", context, 0, PlanStep(skill_name="x"), {})
    assert row.pending_input["step_index"] == 0


def test_approval_targets_the_step_on_screen() -> None:
    from types import SimpleNamespace

    from praxis.orchestration.approvals import ApprovalMixin

    both = [{"status": "awaiting_approval"}, {"status": "awaiting_approval"}]
    task = SimpleNamespace(checklist=both, pending_input={"step_index": 1})
    assert ApprovalMixin._approval_target(task) == 1
    # A stale or missing index falls back to the first step that waits.
    task = SimpleNamespace(
        checklist=[{"status": "awaiting_approval"}, {"status": "completed"}],
        pending_input={"step_index": 1},
    )
    assert ApprovalMixin._approval_target(task) == 0
    task = SimpleNamespace(checklist=both, pending_input=None)
    assert ApprovalMixin._approval_target(task) == 0


def test_one_drive_per_task() -> None:
    from praxis.orchestration.approvals import ApprovalMixin

    class _Orch(ApprovalMixin):
        pass

    orch = _Orch()
    with orch._drive_slot("task-1"):
        with pytest.raises(ValueError, match="still running"):
            with orch._drive_slot("task-1"):
                pass
        with orch._drive_slot("task-2"):
            pass
    with orch._drive_slot("task-1"):
        pass


@pytest.mark.asyncio
async def test_cancel_stops_the_handoff_session(fake_runtime) -> None:
    from praxis.runtime.server import handoff

    manager = fake_runtime()
    cancelled: list[bool] = []
    manager.managed.agent.cancel = lambda: cancelled.append(True)
    await handoff.start("task-1", "delete it")
    assert handoff.cancel("task-1") is True
    assert cancelled == [True]
    assert manager.managed.prompter.answers[0].allow is False
    assert handoff.cancel("task-unknown") is False
