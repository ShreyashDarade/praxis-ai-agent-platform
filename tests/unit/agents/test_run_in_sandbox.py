import pytest

from praxis.core.interfaces import SandboxResult
from praxis.sandbox.settings import SandboxSettings
from praxis.skills.run_in_sandbox import RunInSandboxSkill


class FakeExecutor:
    """Stands in for Docker: 'runs' code by writing a result file into the mount."""

    def __init__(self):
        self.calls = []

    async def run(self, code, *, timeout_seconds=30, scratchpad=None):
        self.calls.append((code, timeout_seconds, scratchpad))
        (scratchpad / "out.csv").write_bytes(b"a,b\n1,2\n")
        (scratchpad / "blob.bin").write_bytes(b"\xff\xfe\x00")
        return SandboxResult(exit_code=0, stdout="done", stderr="")


def _skill(tmp_path, executor):
    return RunInSandboxSkill(executor_factory=lambda: executor, scratchpad_root=str(tmp_path))


def test_it_is_declared_mutating_so_every_call_needs_human_approval():
    assert RunInSandboxSkill.risk == "mutating"


async def test_stages_files_runs_in_the_task_scratchpad_and_returns_outputs(tmp_path):
    executor = FakeExecutor()

    out = await _skill(tmp_path, executor).run(
        code="print('x')", files={"in.txt": "data"}, tenant_id="t1", task_id="task9"
    )

    _code, _timeout, mount = executor.calls[0]
    assert mount == (tmp_path / "t1" / "task9").resolve()
    assert out["exit_code"] == 0 and out["stdout"] == "done"
    by_name = {f["name"]: f for f in out["files"]}
    assert by_name["in.txt"]["content"] == "data"  # staged input is visible
    assert by_name["out.csv"]["content"] == "a,b\n1,2\n"  # produced file read back
    assert by_name["blob.bin"]["content"] is None  # binary: name and size only


async def test_timeout_is_capped(tmp_path):
    executor = FakeExecutor()

    await _skill(tmp_path, executor).run(code="x", timeout_seconds=99999, task_id="t")

    assert executor.calls[0][1] == SandboxSettings().max_timeout_seconds


async def test_hostile_input_file_names_are_rejected_before_anything_runs(tmp_path):
    executor = FakeExecutor()

    with pytest.raises(ValueError, match="cannot stage"):
        await _skill(tmp_path, executor).run(
            code="x", files={"../../etc/cron.d/evil": "boom"}, task_id="t"
        )
    assert executor.calls == []
