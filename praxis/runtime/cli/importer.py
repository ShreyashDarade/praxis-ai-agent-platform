"""`praxis code import <source>`: bring settings over from other coding agents.

Reads only the user's own configuration files at their documented locations and turns
them into Praxis equivalents: MCP servers into `.praxis/mcp.json`, instruction files into
memory filenames, permission rules into `.praxis/settings.local.toml`, and markdown
commands, agents and skills into `.praxis/`.
"""

from __future__ import annotations

import json
import re
import shutil
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

SOURCES = ("claude", "codex", "gemini", "cursor")


@dataclass
class Plan:
    source: str
    mcp: dict[str, dict[str, Any]] = field(default_factory=dict)
    memory_files: list[str] = field(default_factory=list)
    allow: list[str] = field(default_factory=list)
    deny: list[str] = field(default_factory=list)
    copies: list[tuple[Path, Path]] = field(default_factory=list)  # (from, to)
    notes: list[str] = field(default_factory=list)

    def empty(self) -> bool:
        return not (self.mcp or self.memory_files or self.allow or self.deny or self.copies)

    def describe(self) -> str:
        lines = [f"import from {self.source}:"]
        for name, cfg in self.mcp.items():
            lines.append(f"  MCP server {name}: {cfg.get('url') or cfg.get('command')}")
        if self.memory_files:
            lines.append(f"  instruction files read as memory: {', '.join(self.memory_files)}")
        for rule in self.allow:
            lines.append(f"  allow rule: {rule}")
        for rule in self.deny:
            lines.append(f"  deny rule: {rule}")
        for src, dst in self.copies:
            lines.append(f"  copy {src} -> {dst}")
        lines += [f"  note: {n}" for n in self.notes]
        if self.empty():
            lines.append("  nothing to import")
        return "\n".join(lines)


def _read_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _servers(data: dict[str, Any]) -> dict[str, dict[str, Any]]:
    out = {}
    for name, cfg in (data.get("mcpServers") or data.get("mcp_servers") or {}).items():
        if not isinstance(cfg, dict):
            continue
        entry = {k: cfg[k] for k in ("command", "args", "env", "url", "headers") if k in cfg}
        kind = cfg.get("type") or cfg.get("transport")
        entry["type"] = (
            "http"
            if kind in ("http", "streamable-http") or (not kind and cfg.get("url"))
            else ("sse" if kind == "sse" else "stdio")
        )
        if "httpUrl" in cfg:  # Gemini's name for a streamable-HTTP URL
            entry.update(type="http", url=cfg["httpUrl"])
        out[name] = entry
    return out


_CLAUDE_RULE = re.compile(r"^(\w+)(?:\((.*)\))?$")
_TOOL_MAP = {
    "Bash": "bash",
    "Read": "read_file",
    "Edit": "edit_file",
    "Write": "write_file",
    "Glob": "glob",
    "Grep": "grep",
    "WebFetch": "web_fetch",
    "WebSearch": "web_search",
}


def _claude_rule(rule: str) -> str | None:
    m = _CLAUDE_RULE.match(rule.strip())
    if not m or m.group(1) not in _TOOL_MAP:
        return None
    tool, pattern = _TOOL_MAP[m.group(1)], m.group(2)
    if pattern is None:
        return tool
    return f"{tool}({pattern.replace(':*', '*')})"


def build_plan(source: str, cwd: Path, home: Path) -> Plan:
    plan = Plan(source)
    if source == "claude":
        plan.mcp.update(_servers(_read_json(home / ".claude.json")))
        plan.mcp.update(_servers(_read_json(cwd / ".mcp.json")))
        for f in ("CLAUDE.md", "CLAUDE.local.md"):
            if (cwd / f).is_file():
                plan.memory_files.append(f)
        for settings in (
            cwd / ".claude" / "settings.json",
            cwd / ".claude" / "settings.local.json",
        ):
            perms = _read_json(settings).get("permissions", {})
            for key, target in (("allow", plan.allow), ("deny", plan.deny)):
                for rule in perms.get(key, []):
                    converted = _claude_rule(rule)
                    if converted:
                        target.append(converted)
                    else:
                        plan.notes.append(f"skipped rule {rule!r} (no Praxis equivalent)")
        for sub in ("commands", "agents", "skills"):
            folder = cwd / ".claude" / sub
            if folder.is_dir():
                plan.copies.append((folder, cwd / ".praxis" / sub))
    elif source == "codex":
        try:
            data = tomllib.loads((home / ".codex" / "config.toml").read_text(encoding="utf-8"))
        except (OSError, tomllib.TOMLDecodeError):
            data = {}
        plan.mcp.update(_servers(data))
        if (cwd / "AGENTS.md").is_file():
            plan.memory_files.append("AGENTS.md")
    elif source == "gemini":
        plan.mcp.update(_servers(_read_json(home / ".gemini" / "settings.json")))
        plan.mcp.update(_servers(_read_json(cwd / ".gemini" / "settings.json")))
        if (cwd / "GEMINI.md").is_file():
            plan.memory_files.append("GEMINI.md")
        if (cwd / ".gemini" / "commands").is_dir():
            plan.notes.append("Gemini TOML commands are not converted; recreate them as .md")
    elif source == "cursor":
        plan.mcp.update(_servers(_read_json(home / ".cursor" / "mcp.json")))
        plan.mcp.update(_servers(_read_json(cwd / ".cursor" / "mcp.json")))
        if (cwd / ".cursorrules").is_file():
            plan.memory_files.append(".cursorrules")
        rules = cwd / ".cursor" / "rules"
        if rules.is_dir():
            plan.copies.append((rules, cwd / ".praxis" / "rules"))
            plan.notes.append(
                "Cursor .mdc rules are copied to .praxis/rules; list the ones to "
                "load in memory.filenames"
            )
    else:
        raise ValueError(f"unknown source '{source}' (choose from {', '.join(SOURCES)})")
    return plan


def _toml_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, list):
        return "[" + ", ".join(_toml_value(v) for v in value) + "]"
    return json.dumps(str(value))


def apply_plan(plan: Plan, cwd: Path) -> list[str]:
    done: list[str] = []
    if plan.mcp:
        from praxis.runtime.agent.commands.integrations import save_server

        for name, cfg in plan.mcp.items():
            save_server(cwd, name, cfg)
        done.append(f"{len(plan.mcp)} MCP server(s) -> .praxis/mcp.json")
    if plan.memory_files or plan.allow or plan.deny:
        path = cwd / ".praxis" / "settings.local.toml"
        try:
            current = tomllib.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        except tomllib.TOMLDecodeError:
            current = {}
        memory = current.setdefault("memory", {})
        names = list(dict.fromkeys([*memory.get("filenames", ["PRAXIS.md"]), *plan.memory_files]))
        memory["filenames"] = names
        perms = current.setdefault("permissions", {})
        perms["allow"] = list(dict.fromkeys([*perms.get("allow", []), *plan.allow]))
        perms["deny"] = list(dict.fromkeys([*perms.get("deny", []), *plan.deny]))
        lines = []
        for section, values in current.items():
            if not isinstance(values, dict):
                continue
            lines.append(f"[{section}]")
            lines += [
                f"{k} = {_toml_value(v)}" for k, v in values.items() if not isinstance(v, dict)
            ]
            lines.append("")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(lines), encoding="utf-8")
        done.append("memory files and permission rules -> .praxis/settings.local.toml")
    for src, dst in plan.copies:
        dst.mkdir(parents=True, exist_ok=True)
        for item in src.rglob("*"):
            if item.is_file():
                target = dst / item.relative_to(src)
                if not target.exists():
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(item, target)
        done.append(f"copied {src.name} -> {dst}")
    return done
