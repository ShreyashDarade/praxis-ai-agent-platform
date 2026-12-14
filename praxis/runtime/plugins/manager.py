"""Installs, lists, enables and loads plugins.

A plugin is a folder with `plugin.toml`:

    name = "git-helper"
    version = "1.0.0"
    description = "..."
    permissions = ["commands", "skills", "hooks", "tools"]   # what it may contribute
    commands = "commands"      # folder of slash-command .md files   (needs "commands")
    skills   = "skills"        # folder of <name>/SKILL.md           (needs "skills")
    python_tools = "tools.py"  # python file with register(registry) (needs "tools" + allow_code)
    [[tools]]                  # a command-line tool: JSON args on stdin, text out   (needs "tools")
    name = "word_count"
    description = "Count words in a file"
    command = "python wc.py"
    category = "read"          # read | edit | exec | network (decides the permission path)
    input_schema = { type = "object", properties = { path = { type = "string" } } }
    [[hooks.pre_tool_use]]     # same shape as settings hooks        (needs "hooks")
    command = "python guard.py"

A plugin contributes ONLY what its `permissions` list declares; anything else is
refused with a note. Command tools run in their own process (isolated from the
agent) and go through normal tool permissions. Python tools run inside the agent,
so they also need `plugins.allow_code = true`.
"""

from __future__ import annotations

import importlib.util
import json
import shutil
import tomllib
from dataclasses import dataclass
from pathlib import Path

from pydantic import ValidationError

from praxis.runtime.config.schema import PluginsSection
from praxis.runtime.kernel.errors import RuntimeFault
from praxis.runtime.kernel.registry import Registry
from praxis.runtime.kernel.shell import run_command
from praxis.runtime.kernel.types import ToolOutput
from praxis.runtime.plugins.manifest import (  # noqa: F401 - re-export
    KNOWN_PERMISSIONS,
    PluginManifest,
    ToolEntry,
)
from praxis.runtime.plugins.marketplace import MarketplaceEntry
from praxis.runtime.tools.base import Category, Tool


class PluginError(RuntimeFault):
    pass


@dataclass
class InstalledPlugin:
    name: str
    version: str
    description: str
    path: Path
    enabled: bool = True

    def manifest(self) -> PluginManifest | None:
        """The validated manifest, or None if unreadable or invalid (a broken plugin is inert)."""
        try:
            return read_manifest(self.path / "plugin.toml")
        except PluginError:
            return None


def read_manifest(path: Path) -> PluginManifest:
    try:
        with path.open("rb") as handle:
            return PluginManifest.model_validate(tomllib.load(handle))
    except OSError as exc:
        raise PluginError(f"cannot read {path.name}: {exc}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise PluginError(f"{path.name} is not valid TOML: {exc}") from exc
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(map(str, e['loc'])) or 'manifest'}: {e['msg']}" for e in exc.errors()
        )
        raise PluginError(f"invalid {path.name}: {problems}") from exc


def version_key(version: str) -> tuple:
    parts = []
    for piece in str(version).split("."):
        parts.append((0, int(piece)) if piece.isdigit() else (1, piece))
    return tuple(parts)


class PluginManager:
    def __init__(self, home: Path, config: PluginsSection) -> None:
        self._root = home / "plugins"
        self._state = self._root / "installed.json"
        self._config = config
        self.notes: list[str] = []

    def _allowed(self, plugin: InstalledPlugin, permission: str, what: str) -> bool:
        manifest = plugin.manifest()
        declared = set(manifest.permissions) if manifest else set()
        if permission in declared:
            return True
        self.notes.append(
            f"plugin '{plugin.name}' provides {what} but does not declare the "
            f"'{permission}' permission; ignored"
        )
        return False

    # -- state ------------------------------------------------------------- #

    def _read(self) -> dict[str, dict]:
        try:
            data = json.loads(self._state.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (FileNotFoundError, ValueError):
            return {}  # missing or damaged state: treat as nothing installed

    def _write(self, data: dict[str, dict]) -> None:
        self._root.mkdir(parents=True, exist_ok=True)
        self._state.write_text(json.dumps(data, indent=1), encoding="utf-8")

    def installed(self) -> list[InstalledPlugin]:
        out = []
        for name, row in sorted(self._read().items()):
            path = Path(row["path"])
            if (path / "plugin.toml").is_file():
                out.append(
                    InstalledPlugin(
                        name,
                        row.get("version", "0"),
                        row.get("description", ""),
                        path,
                        row.get("enabled", True),
                    )
                )
        return out

    def active(self) -> list[InstalledPlugin]:
        wanted = set(self._config.enabled)
        return [
            p
            for p in self.installed()
            if p.enabled and (not wanted or p.name in wanted) and p.manifest() is not None
        ]

    # -- install / remove ------------------------------------------------------- #

    async def install(self, entry: MarketplaceEntry) -> InstalledPlugin:
        return await self.install_source(entry.source, base=entry.catalog_dir, name_hint=entry.name)

    async def install_source(
        self, source: dict, *, base: Path | None = None, name_hint: str = ""
    ) -> InstalledPlugin:
        staging = self._root / ".staging"
        shutil.rmtree(staging, ignore_errors=True)
        self._root.mkdir(parents=True, exist_ok=True)
        kind = source.get("type")
        if kind == "path":
            origin = (
                Path(source["path"])
                if Path(source["path"]).is_absolute()
                else (base or Path.cwd()) / source["path"]
            )
            if not origin.is_dir():
                raise PluginError(f"plugin source not found: {origin}")
            if self._root.resolve().is_relative_to(origin.resolve()):
                raise PluginError(
                    "plugin source contains the plugin store; choose a narrower folder"
                )
            shutil.copytree(origin, staging)
        elif kind == "git":
            ref = f'--branch "{source["ref"]}" ' if source.get("ref") else ""
            result = await run_command(
                f'git clone --depth 1 {ref}"{source["url"]}" "{staging}"',
                cwd=self._root,
                timeout=300,
            )
            if result.exit_code != 0:
                raise PluginError(f"git clone failed: {result.output.strip()}")
            shutil.rmtree(staging / ".git", ignore_errors=True)
        else:
            raise PluginError(f"unknown plugin source type: {kind!r}")

        manifest_path = staging / "plugin.toml"
        if not manifest_path.is_file():
            shutil.rmtree(staging, ignore_errors=True)
            raise PluginError("plugin has no plugin.toml")
        try:
            manifest = read_manifest(manifest_path)
        except PluginError:
            shutil.rmtree(staging, ignore_errors=True)
            raise
        name = manifest.name or name_hint
        if not name or "/" in name or "\\" in name or name.startswith("."):
            shutil.rmtree(staging, ignore_errors=True)
            raise PluginError(f"invalid plugin name {name!r}")
        target = self._root / name
        shutil.rmtree(target, ignore_errors=True)
        shutil.move(str(staging), str(target))
        data = self._read()
        data[name] = {
            "path": str(target),
            "version": manifest.version,
            "description": manifest.description,
            "enabled": True,
        }
        self._write(data)
        return InstalledPlugin(name, data[name]["version"], data[name]["description"], target)

    def remove(self, name: str) -> bool:
        data = self._read()
        row = data.pop(name, None)
        if row is None:
            return False
        shutil.rmtree(row["path"], ignore_errors=True)
        self._write(data)
        return True

    def set_enabled(self, name: str, enabled: bool) -> bool:
        data = self._read()
        if name not in data:
            return False
        data[name]["enabled"] = enabled
        self._write(data)
        return True

    # -- contributions ----------------------------------------------------------- #

    def command_dirs(self) -> list[Path]:
        return [
            p.path / m.commands
            for p in self.active()
            if (m := p.manifest()) and m.commands and self._allowed(p, "commands", "slash commands")
        ]

    def skill_dirs(self) -> list[Path]:
        return [
            p.path / m.skills
            for p in self.active()
            if (m := p.manifest()) and m.skills and self._allowed(p, "skills", "skills")
        ]

    def hooks(self) -> dict[str, list[dict]]:
        merged: dict[str, list[dict]] = {}
        for plugin in self.active():
            manifest = plugin.manifest()
            hooks = manifest.hooks if manifest else {}
            if hooks and self._allowed(plugin, "hooks", "hooks"):
                for event, rows in hooks.items():
                    merged.setdefault(event, []).extend(rows)
        return merged

    def tool_classes(self) -> tuple[dict[str, type[Tool]], list[str]]:
        """(tools, notes). Command tools need "tools"; python tools also need allow_code."""
        tools: Registry[type[Tool]] = Registry("plugin tool")
        notes: list[str] = []
        for plugin in self.active():
            manifest = plugin.manifest()
            if manifest is None:
                continue
            entries, module_file = manifest.tools, manifest.python_tools
            if not (entries or module_file) or not self._allowed(plugin, "tools", "tools"):
                continue
            for entry in entries:
                try:
                    cls = make_command_tool(plugin, entry)
                    tools.register(cls.name, cls)
                except Exception as exc:  # noqa: BLE001 - bad manifest entry or duplicate name
                    notes.append(f"plugin '{plugin.name}': tool entry rejected: {exc}")
            if not module_file:
                continue
            if not self._config.allow_code:
                notes.append(
                    f"plugin '{plugin.name}' has python tools but plugins.allow_code is false"
                )
                continue
            spec = importlib.util.spec_from_file_location(
                f"praxis_plugin_{plugin.name}", plugin.path / module_file
            )
            if spec is None or spec.loader is None:
                notes.append(f"plugin '{plugin.name}': cannot load {module_file}")
                continue
            try:
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
                module.register(tools)
            except Exception as exc:  # noqa: BLE001 - a plugin's bug must not stop the session
                notes.append(f"plugin '{plugin.name}' failed to load its tools: {exc}")
        return dict(tools.items()), notes + self.notes


_CATEGORIES = {c.value: c for c in Category}


def make_command_tool(plugin: InstalledPlugin, raw: dict) -> type[Tool]:
    """A Tool class that runs the plugin's command in its own process."""
    try:
        entry = ToolEntry.model_validate(raw)
    except ValidationError as exc:
        problems = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())
        raise PluginError(f"tool {raw.get('name')!r}: {problems}") from exc
    name, command, category = entry.name, entry.command, _CATEGORIES[entry.category]
    schema, plugin_dir, timeout = entry.input_schema, plugin.path, entry.timeout_seconds

    class CommandTool(Tool):
        async def run(self, args, ctx):
            import json as _json
            import os as _os

            env = {
                **_os.environ,
                "PRAXIS_PLUGIN_DIR": str(plugin_dir),
                "PRAXIS_SCRATCH_DIR": str(ctx.scratch_dir),
            }
            result = await run_command(
                command,
                cwd=ctx.cwd,
                env=env,
                timeout=timeout,
                stdin_data=_json.dumps(args).encode("utf-8"),
            )
            if result.timed_out:
                return ToolOutput(f"plugin tool {name} timed out after {timeout}s", is_error=True)
            if result.exit_code != 0:
                return ToolOutput(
                    f"plugin tool {name} exited {result.exit_code}\n{result.output}", is_error=True
                )
            return ToolOutput(result.output or "(no output)")

        def match_target(self, args):
            return str(args.get("path") or args.get("target") or "")

        def paths(self, args):
            return [str(args["path"])] if isinstance(args.get("path"), str) else []

    CommandTool.name = name
    CommandTool.description = f"[plugin {plugin.name}] " + entry.description
    CommandTool.input_schema = schema
    CommandTool.category = category
    CommandTool.__name__ = f"PluginTool_{name}"
    return CommandTool
