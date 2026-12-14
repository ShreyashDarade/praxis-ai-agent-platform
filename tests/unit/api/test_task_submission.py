"""POST /intent: inline keeps old behaviour; queued enqueues and answers 202."""
import pytest
from fastapi import Response

from praxis.security.principal import Principal

ALICE = Principal(tenant_id="t-1", user_id="alice", roles=("analyst",))


class FakeOrchestrator:
    def __init__(self):
        self.calls = []

    async def start_task(self, text, **kw):
        self.calls.append(("start", text, kw["principal"]))
        return "task-inline"

    async def create_task(self, text, **kw):
        self.calls.append(("create", text, kw["principal"]))
        return "task-queued"


class FakeQueue:
    def __init__(self):
        self.enqueued = []

    async def enqueue(self, task_id, *, principal):
        self.enqueued.append((task_id, principal))


@pytest.fixture
def fake_main(monkeypatch):
    """Swaps the composition root's singletons (praxis.api.container), which
    is where the route resolves its orchestrator and queue."""
    from praxis.api import container

    orchestrator, queue = FakeOrchestrator(), FakeQueue()
    monkeypatch.setattr(container, "get_orchestrator", lambda: orchestrator)
    monkeypatch.setattr(container, "get_task_queue", lambda: queue)
    monkeypatch.setenv("PRAXIS_DATABASE_URL", "postgresql+asyncpg://u:p@h/d")
    return orchestrator, queue


async def test_inline_mode_runs_the_task_in_the_request(fake_main, monkeypatch):
    from praxis.api.routes.tasks import _submit

    monkeypatch.setenv("PRAXIS_EXECUTION_MODE", "inline")
    orchestrator, queue = fake_main
    response = Response()

    result = await _submit("hello", principal=ALICE, response=response)

    assert result == {"task_id": "task-inline"}
    assert orchestrator.calls == [("start", "hello", ALICE)]
    assert queue.enqueued == [] and response.status_code == 200  # left untouched


async def test_queued_mode_persists_enqueues_as_the_submitter_and_returns_202(
    fake_main, monkeypatch
):
    from praxis.api.routes.tasks import _submit

    monkeypatch.setenv("PRAXIS_EXECUTION_MODE", "queued")
    orchestrator, queue = fake_main
    response = Response()

    result = await _submit("hello", principal=ALICE, response=response)

    assert result == {"task_id": "task-queued", "status": "queued"}
    assert [c[0] for c in orchestrator.calls] == ["create"]  # never ran inline
    assert queue.enqueued == [("task-queued", ALICE)]  # as alice, not system
    assert response.status_code == 202
