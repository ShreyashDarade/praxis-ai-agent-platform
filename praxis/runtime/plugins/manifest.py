"""`plugin.toml`, as typed pydantic models.

    name = "release-tools"
    version = "1.2.0"
    description = "Release helpers"
    permissions = ["commands", "skills", "hooks", "tools"]
    commands = "commands"        # folder of slash-command templates, inside the plugin
    skills = "skills"            # folder of skills, inside the plugin
    python_tools = "tools.py"    # needs plugins.allow_code
    [hooks]                      # same shape as the hooks settings section
    [[tools]]                    # command tools, run in their own process
    name = "lint_changed"
    command = "python lint.py"
    category = "exec"

Folder and file references must stay inside the plugin: a manifest cannot
point a contribution at `../../somewhere`. Tool entries are validated one
by one (`ToolEntry`), so one bad entry is reported and skipped without
disabling the rest of the plugin.
"""

from __future__ import annotations

from pathlib import PurePosixPath
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

Permission = Literal["commands", "skills", "hooks", "tools"]
KNOWN_PERMISSIONS: frozenset[str] = frozenset(Permission.__args__)  # type: ignore[attr-defined]


def _inside_plugin(value: str | None) -> str | None:
    if value is None:
        return None
    path = PurePosixPath(value.replace("\\", "/"))
    if not value.strip() or path.is_absolute() or ".." in path.parts or ":" in value:
        raise ValueError(f"{value!r} must be a relative path inside the plugin")
    return value


class PluginManifest(BaseModel):
    # Unknown keys (author, homepage, ...) are allowed and ignored.
    model_config = ConfigDict(extra="ignore")

    name: str | None = Field(default=None, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
    version: str = "0"
    description: str = ""
    permissions: list[Permission] = Field(default_factory=list)
    commands: str | None = None
    skills: str | None = None
    python_tools: str | None = None
    hooks: dict[str, list[dict[str, Any]]] = Field(default_factory=dict)
    tools: list[dict[str, Any]] = Field(default_factory=list)  # each checked as a ToolEntry

    @field_validator("commands", "skills", "python_tools")
    @classmethod
    def _paths_inside(cls, value: str | None) -> str | None:
        return _inside_plugin(value)

    @field_validator("version", mode="before")
    @classmethod
    def _version_text(cls, value: Any) -> str:
        return str(value)


class ToolEntry(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str = Field(pattern=r"^[a-z][a-z0-9_]{1,40}$")
    command: str = Field(min_length=1)
    category: Literal["read", "edit", "exec", "network", "meta"] = "exec"
    description: str = ""
    input_schema: dict[str, Any] = Field(
        default_factory=lambda: {"type": "object", "properties": {}}
    )
    timeout_seconds: int = Field(default=120, ge=1, le=3600)

