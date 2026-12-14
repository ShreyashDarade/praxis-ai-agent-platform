"""The Docker executor mounts the scratchpad and keeps its isolation flags.
Uses a fake Docker client: no daemon needed."""
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from praxis.sandbox import executor as ex


@pytest.fixture
def sandbox(monkeypatch):
    client = MagicMock()
    container = MagicMock()
    container.wait.return_value = {"StatusCode": 0}
    container.logs.return_value = b"ok"
    container.attrs = {"State": {"OOMKilled": False}}
    client.containers.run.return_value = container
    monkeypatch.setattr(ex, "build_docker_client", lambda _host=None: client)
    return ex.DockerSandboxExecutor(), client


async def test_scratchpad_is_mounted_rw_and_becomes_the_working_dir(sandbox, tmp_path):
    executor, client = sandbox

    await executor.run("print(1)", scratchpad=Path(tmp_path))

    kwargs = client.containers.run.call_args.kwargs
    assert kwargs["volumes"] == {str(tmp_path): {"bind": "/scratch", "mode": "rw"}}
    assert kwargs["working_dir"] == "/scratch"


async def test_without_a_scratchpad_nothing_is_mounted(sandbox):
    executor, client = sandbox

    await executor.run("print(1)")

    kwargs = client.containers.run.call_args.kwargs
    assert kwargs["volumes"] is None and kwargs["working_dir"] == "/tmp"


async def test_isolation_flags_hold_with_a_mount(sandbox, tmp_path):
    executor, client = sandbox

    await executor.run("x", scratchpad=Path(tmp_path))

    kwargs = client.containers.run.call_args.kwargs
    assert kwargs["network_mode"] == "none"
    assert kwargs["read_only"] is True
    assert kwargs["cap_drop"] == ["ALL"]
    assert kwargs["user"] == "nobody"
