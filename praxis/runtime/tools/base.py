from __future__ import annotations

import abc
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Protocol

from praxis.runtime.config.schema import Settings
from praxis.runtime.kernel.errors import ToolError
from praxis.runtime.kernel.registry import Registry
from praxis.runtime.kernel.types import ToolOutput


class Category(str, Enum):
    READ = "read"  # inspects files or state; never changes anything
    EDIT = "edit"  # changes files
    EXEC = "exec"  # runs commands
    NETWORK = "network"  # touches the network or a browser
    META = "meta"  # agent bookkeeping (todos, skills, plan mode)


class Checkpointer(Protocol):
    def snapshot(self, path: Path) -> None: ...

    def mark_written(self, path: Path) -> None: ...


@dataclass
class ToolContext:
    """Everything a tool may touch, injected by the agent layer.

    Tools never import the agent; they receive capabilities here, which keeps
    the dependency arrow pointing one way and makes every tool testable alone.
    """

    cwd: Path
    settings: Settings
    scratch_dir: Path  # private temp folder for this session
    session_id: str
    checkpointer: Checkpointer | None = None
    services: dict[str, Any] = field(default_factory=dict)  # tasks, skills, worktrees, ...
    request_mode: Callable[[str], None] | None = None

    def resolve(self, raw: str) -> Path:
        path = Path(raw).expanduser()
        return (path if path.is_absolute() else self.cwd / path).resolve()

    def service(self, name: str) -> Any:
        try:
            return self.services[name]
        except KeyError:
            raise ToolError(f"the '{name}' service is not available in this session") from None


class Tool(abc.ABC):
    name: str
    description: str
    input_schema: dict[str, Any]
    category: Category = Category.META

    def match_target(self, args: dict[str, Any]) -> str:
        """The string permission rules match against (a path, command, URL...)."""
        return ""

    def paths(self, args: dict[str, Any]) -> list[str]:
        """Raw file paths this call would touch, for workspace-boundary checks."""
        return []

    def describe(self, args: dict[str, Any]) -> str:
        target = self.match_target(args)
        return f"{self.name}({target})" if target else self.name

    @abc.abstractmethod
    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolOutput: ...

    def spec(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "input_schema": self.input_schema,
        }


TOOLS: Registry[type[Tool]] = Registry("tool")


def register_tool(cls: type[Tool]) -> type[Tool]:
    TOOLS.register(cls.name, cls)
    return cls


def validate_args(schema: dict[str, Any], args: dict[str, Any]) -> str | None:
    """Minimal JSON-schema check (required keys and primitive types); None = ok."""
    props = schema.get("properties", {})
    for key in schema.get("required", []):
        if key not in args:
            return f"missing required argument '{key}'"
    kinds = {
        "string": str,
        "integer": int,
        "boolean": bool,
        "number": (int, float),
        "array": list,
        "object": dict,
    }
    for key, value in args.items():
        expected = props.get(key, {}).get("type")
        if expected in kinds and not isinstance(value, kinds[expected]):
            return f"argument '{key}' must be of type {expected}"
        if expected == "integer" and isinstance(value, bool):
            return f"argument '{key}' must be of type integer"
    return None


class ToolSet:
    """The tools active for one session: registry + settings + plugin additions."""

    def __init__(self, settings: Settings, extra: dict[str, type[Tool]] | None = None) -> None:
        cfg = settings.tools
        classes = dict(TOOLS.items())
        self.skipped: list[str] = []
        for name, cls in (extra or {}).items():
            if name in classes:
                self.skipped.append(
                    f"plugin tool '{name}' ignored: it would replace a built-in tool"
                )
            else:
                classes[name] = cls
        self._tools: dict[str, Tool] = {}
        for name, cls in sorted(classes.items()):
            if cfg.enabled is not None and name not in cfg.enabled:
                continue
            if name in cfg.disabled:
                continue
            if name == "browser" and not cfg.browser.enabled:
                continue
            if name == "praxis_platform" and not settings.platform.base_url:
                continue
            if name == "computer" and not cfg.computer.enabled:
                continue
            if name == "android" and not cfg.android.enabled:
                continue
            if name == "remote_exec" and not cfg.remote.hosts:
                continue
            if name.startswith("chrome_") and not cfg.chrome.enabled:
                continue
            if name == "google_workspace":
                from praxis.runtime.tools.builtin.workspace import connected

                if not connected(settings.home):
                    continue
            self._tools[name] = cls()

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def add(self, tool: Tool) -> bool:
        """Adds a tool built at runtime (an MCP server's tool); never replaces one."""
        if tool.name in self._tools:
            return False
        self._tools[tool.name] = tool
        return True

    def remove_prefix(self, prefix: str) -> int:
        names = [n for n in self._tools if n.startswith(prefix)]
        for n in names:
            del self._tools[n]
        return len(names)

    def names(self) -> list[str]:
        return sorted(self._tools)

    def specs(self) -> list[dict[str, Any]]:
        return [t.spec() for t in self._tools.values()]

    def __iter__(self):
        return iter(self._tools.values())
