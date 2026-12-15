"""Git worktrees: isolated checkouts on their own branch."""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from pathlib import Path

from praxis.runtime.kernel.errors import RuntimeFault
from praxis.runtime.kernel.shell import run_command

_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


class WorktreeError(RuntimeFault):
    pass


@dataclass
class WorktreeInfo:
    name: str
    branch: str
    path: Path


class WorktreeManager:
    def __init__(
        self,
        repo_root: Path,
        base_dir: Path,
        branch_prefix: str = "praxis/",
        registry: Path | None = None,
        owner: str = "",
    ) -> None:
        self.repo_root = repo_root.resolve()
        self._base = base_dir
        self._prefix = branch_prefix
        self._registry = registry  # name -> {branch, path, owner (session), repo, created}
        self._owner = owner

    def _read(self) -> dict[str, dict]:
        if self._registry and self._registry.is_file():
            try:
                return json.loads(self._registry.read_text(encoding="utf-8"))
            except ValueError:
                return {}
        return {}

    def _write(self, data: dict[str, dict]) -> None:
        if self._registry:
            self._registry.parent.mkdir(parents=True, exist_ok=True)
            self._registry.write_text(json.dumps(data, indent=1), encoding="utf-8")

    def associations(self) -> dict[str, dict]:
        """Which session created which worktree on which branch (survives restarts)."""
        return self._read()

    @staticmethod
    async def find_repo_root(cwd: Path) -> Path | None:
        result = await run_command("git rev-parse --show-toplevel", cwd=cwd, timeout=15)
        return (
            Path(result.output.strip()) if result.exit_code == 0 and result.output.strip() else None
        )

    async def _git(self, args: str) -> str:
        result = await run_command(f"git {args}", cwd=self.repo_root, timeout=60)
        if result.exit_code != 0:
            raise WorktreeError(result.output.strip() or f"git {args} failed")
        return result.output

    async def create(self, name: str, base: str = "HEAD") -> WorktreeInfo:
        if not _NAME.match(name):
            raise WorktreeError(f"invalid worktree name '{name}'")
        path = (self._base / name).resolve()
        branch = f"{self._prefix}{name}"
        self._base.mkdir(parents=True, exist_ok=True)
        data = self._read()
        if name in data and Path(data[name]["path"]).exists():
            raise WorktreeError(
                f"worktree '{name}' already exists (owned by session {data[name]['owner']})"
            )
        await self._git(f'worktree add -b "{branch}" "{path}" {base}')
        data[name] = {
            "branch": branch,
            "path": str(path),
            "owner": self._owner,
            "repo": str(self.repo_root),
            "created": time.strftime("%Y-%m-%dT%H:%M:%S"),
        }
        self._write(data)
        return WorktreeInfo(name, branch, path)

    async def remove(self, name: str, *, force: bool = False) -> None:
        path = (self._base / name).resolve()
        await self._git(f'worktree remove {"--force " if force else ""}"{path}"')
        await run_command(f'git branch -D "{self._prefix}{name}"', cwd=self.repo_root, timeout=30)
        data = self._read()
        data.pop(name, None)
        self._write(data)

    async def prune(self) -> list[str]:
        """Forgets worktrees whose folders are gone (git's own prune, plus the registry)."""
        await self._git("worktree prune")
        data = self._read()
        gone = [n for n, row in data.items() if not Path(row["path"]).exists()]
        for name in gone:
            data.pop(name)
            await run_command(
                f'git branch -D "{self._prefix}{name}"', cwd=self.repo_root, timeout=30
            )
        self._write(data)
        return gone

    async def list(self) -> list[WorktreeInfo]:
        out = await self._git("worktree list --porcelain")
        found: list[WorktreeInfo] = []
        path = branch = None
        for line in out.splitlines() + [""]:
            if line.startswith("worktree "):
                path = Path(line[9:])
            elif line.startswith("branch "):
                branch = line[7:].removeprefix("refs/heads/")
            elif not line and path is not None:
                if branch and branch.startswith(self._prefix):
                    found.append(WorktreeInfo(branch.removeprefix(self._prefix), branch, path))
                path = branch = None
        return found

