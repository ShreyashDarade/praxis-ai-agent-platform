# praxis/skills/run_in_sandbox.py
"""`run_in_sandbox`: run Python in a throwaway Docker container with a
per-task scratchpad mounted at `/scratch`.

This is the "give the agent a computer" skill. The planner can stage input
files, run a script that reads and writes them, and get the produced files
back, for work no existing tool covers (reshape a file, run an analysis,
render something) without the platform needing a new connector for it.

Why it is safe to offer:

- **`risk = "mutating"`**, so the orchestrator's existing risk policy pauses
  every call for human approval, bound to the exact code and files. Nothing
  runs until a person approves what will run.
- The container has **no network**, a read-only root, dropped capabilities,
  `nobody` as its user, and CPU/memory/pid limits (see
  `praxis.sandbox.executor.DockerSandboxExecutor`).
- The scratchpad is the only writable shared path, scoped to this tenant and
  task, size-capped, and read back with symlink/traversal protection
  (`praxis.sandbox.scratchpad`).

**Off by default**, like the web tools: it needs a Docker daemon and runs
arbitrary code, so registration requires `PRAXIS_SANDBOX_SKILL_ENABLED=true`.
All limits (container bounds, timeouts, scratchpad quotas) come from
`praxis.sandbox.settings.SandboxSettings`.
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable
from typing import Any

from praxis.capabilities.registry import register_skill
from praxis.capabilities.skill import Skill, SkillConfigurationError
from praxis.core.interfaces import SandboxExecutor
from praxis.sandbox.scratchpad import Scratchpad, ScratchpadError
from praxis.sandbox.settings import SandboxSettings, sandbox_settings, skill_enabled


def _default_executor() -> SandboxExecutor:
    from praxis.sandbox.executor import DockerSandboxExecutor

    try:
        return DockerSandboxExecutor.from_settings(sandbox_settings())
    except Exception as exc:  # noqa: BLE001 - surfaced as a configuration problem
        raise SkillConfigurationError(f"the Docker sandbox is not available: {exc}") from exc


class RunInSandboxSkill(Skill):
    name = "run_in_sandbox"
    risk = "mutating"
    inputs = {
        "code": "Python source to run in the container (stdlib only; no network)",
        "files": "optional mapping of file name to text, written to /scratch before the run",
        "timeout_seconds": "optional wall-clock limit in seconds (configured default and cap)",
    }
    outputs = {
        "exit_code": "process exit code (0 = success, 124 = timed out)",
        "stdout": "captured standard output",
        "stderr": "captured standard error",
        "files": "files present in /scratch afterwards: name, size and, for small text, content",
    }

    def __init__(
        self,
        executor_factory: Callable[[], SandboxExecutor] = _default_executor,
        scratchpad_root: str | None = None,
        settings: SandboxSettings | None = None,
    ) -> None:
        self._executor_factory = executor_factory
        self._root = scratchpad_root
        self._settings = settings

    async def run(self, **kwargs: Any) -> Any:
        settings = self._settings or sandbox_settings()
        code = kwargs["code"]
        files = kwargs.get("files") or {}
        requested = int(kwargs.get("timeout_seconds") or settings.default_timeout_seconds)
        if requested < 1:
            raise ValueError("`timeout_seconds` must be at least 1")
        timeout = min(requested, settings.max_timeout_seconds)
        if not isinstance(files, dict):
            raise ValueError("`files` must be a mapping of file name to text")

        pad = Scratchpad(
            self._root or settings.scratchpad_root,
            kwargs.get("tenant_id") or "default",
            kwargs["task_id"],
            max_file_bytes=settings.max_file_bytes,
            max_total_bytes=settings.max_total_bytes,
            max_files=settings.max_files,
        )
        try:
            for name, content in files.items():
                pad.write(name, content)
        except ScratchpadError as exc:
            raise ValueError(f"cannot stage input files: {exc}") from exc

        result = await self._executor_factory().run(
            code, timeout_seconds=timeout, scratchpad=pad.ensure()
        )
        return {
            "exit_code": result.exit_code,
            "stdout": result.stdout,
            "stderr": result.stderr,
            "files": self._collect(pad, settings.inline_bytes),
        }

    @staticmethod
    def _collect(pad: Scratchpad, inline_bytes: int) -> list[dict[str, Any]]:
        # Small text files come back inline; larger or binary files are listed
        # by name and size only, so one big output cannot flood the plan.
        collected: list[dict[str, Any]] = []
        for entry in pad.list()[: pad.max_files]:
            item: dict[str, Any] = {"name": entry.name, "size": entry.size, "content": None}
            if entry.size <= inline_bytes:
                # Binary or unreadable files keep content=None (name and size only).
                with contextlib.suppress(UnicodeDecodeError, ScratchpadError):
                    item["content"] = pad.read(entry.name).decode("utf-8")
            collected.append(item)
        return collected


if skill_enabled():
    register_skill(RunInSandboxSkill())
