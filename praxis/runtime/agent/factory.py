"""Wires one session: settings in, a ready-to-run Agent out."""

from __future__ import annotations

import re
from pathlib import Path

from praxis.runtime.agent.loop import Agent
from praxis.runtime.agent.session import Session, new_session_id
from praxis.runtime.checkpoints import CheckpointStore, WorktreeManager
from praxis.runtime.config import Settings, runtime_home
from praxis.runtime.config.schema import HookCommand
from praxis.runtime.hooks import EVENTS, HookRunner
from praxis.runtime.kernel.errors import ConfigError
from praxis.runtime.memory import load_memory
from praxis.runtime.models import create_model
from praxis.runtime.models.base import ModelClient
from praxis.runtime.permissions import PermissionEngine, Prompter
from praxis.runtime.plugins import PluginManager
from praxis.runtime.scratchpad import ProjectScratchpad
from praxis.runtime.skills import SkillIndex
from praxis.runtime.tasks import TaskManager
from praxis.runtime.tools import ToolSet
from praxis.sandbox.scratchpad import Scratchpad

SESSION_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


def _apply_agent_type(settings: Settings, cwd: Path, home: Path, mode: str | None):
    """Runs the main session as a custom agent type (`--agent reviewer`)."""
    from praxis.runtime.agent.subagents import load_agent_types

    kind = load_agent_types(cwd, home).get(settings.agent.agent_type or "")
    if kind is None:
        raise ConfigError(f"unknown agent type '{settings.agent.agent_type}'")
    tools = settings.tools.model_copy(
        update={
            "enabled": kind.tools if kind.tools is not None else settings.tools.enabled,
            "disabled": sorted({*settings.tools.disabled, *kind.disallowed}),
        }
    )
    agent = settings.agent.model_copy(
        update={
            "system_prompt_append": (
                settings.agent.system_prompt_append + "\n\n" + kind.prompt
            ).strip()
        }
    )
    update: dict = {"tools": tools, "agent": agent}
    if kind.model:
        update["model"] = settings.model.model_copy(update={"name": kind.model})
    return settings.model_copy(update=update), ("read_only" if kind.read_only else mode)


def cfg_allows(settings: Settings, name: str) -> bool:
    """tools.enabled / tools.disabled apply to MCP tools too (exact names or `mcp__server__*`)."""
    from fnmatch import fnmatch

    cfg = settings.tools
    if any(fnmatch(name, pat) for pat in cfg.disabled):
        return False
    return cfg.enabled is None or any(fnmatch(name, pat) for pat in cfg.enabled)


async def build_agent(
    settings: Settings,
    cwd: str | Path | None = None,
    *,
    model: ModelClient | None = None,
    prompter: Prompter | None = None,
    session_id: str | None = None,
    resume: bool = False,
    mode: str | None = None,
) -> Agent:
    cwd_path = Path(cwd or Path.cwd()).resolve()
    home = runtime_home({"PRAXIS_CODE_HOME": settings.home} if settings.home else {})
    sid = session_id or new_session_id()
    if not SESSION_ID.match(sid):
        raise ConfigError(f"invalid session id {sid!r} (letters, digits, '.', '_' and '-' only)")
    directory = home / "sessions" / sid
    if resume and not (directory / "transcript.jsonl").is_file():
        raise ConfigError(f"cannot resume: no saved session '{sid}'")
    directory.mkdir(parents=True, exist_ok=True)
    meta_path = directory / "meta.json"
    if not meta_path.exists():
        import json as _json
        import time as _time

        meta_path.write_text(
            _json.dumps({"cwd": str(cwd_path), "created": _time.strftime("%Y-%m-%dT%H:%M:%S")}),
            encoding="utf-8",
        )
    if settings.agent.agent_type:
        settings, mode = _apply_agent_type(settings, cwd_path, home, mode)

    scratch = Scratchpad(home / "scratch", "local", sid)
    scratch.ensure()

    plugins = PluginManager(home, settings.plugins)
    plugin_tools, _notes = plugins.tool_classes()

    # Plugin hooks join the configured ones (data, always safe to load).
    hooks_cfg = settings.hooks.model_copy(deep=True)
    for event, rows in plugins.hooks().items():
        if event in EVENTS:
            getattr(hooks_cfg, event).extend(HookCommand(**row) for row in rows)

    skills = SkillIndex(set(settings.skills.disabled), state_file=home / "skills-state.json")
    if settings.skills.enabled:
        skills.load_dir(home / "skills", "user")
        skills.load_dir(cwd_path / ".praxis" / "skills", "project")
        for extra in settings.skills.extra_dirs:
            skills.load_dir(Path(extra).expanduser(), "extra")
        for directory_ in plugins.skill_dirs():
            skills.load_dir(directory_, "plugin")

    permissions = PermissionEngine(
        settings.permissions, cwd=cwd_path, scratch_dir=scratch.path, mode=mode
    )
    repo_root = await WorktreeManager.find_repo_root(cwd_path)

    session = Session(
        id=sid,
        cwd=cwd_path,
        home=home,
        settings=settings,
        directory=directory,
        scratch=scratch,
        checkpoints=CheckpointStore(
            directory / "checkpoints", max_snapshots=settings.checkpoints.max_snapshots
        ),
        tasks=TaskManager(directory / "tasks", max_running=settings.tasks.max_background),
        permissions=permissions,
        hooks=HookRunner(hooks_cfg, cwd=cwd_path, session_id=sid, shell=settings.tools.bash.shell),
        tools=ToolSet(settings, extra=plugin_tools),
        skills=skills,
        plugins=plugins,
        memory=load_memory(cwd_path, home, settings.memory),
        worktrees=(
            WorktreeManager(
                repo_root, home / "worktrees" / sid, registry=home / "worktrees.json", owner=sid
            )
            if repo_root
            else None
        ),
        original_cwd=cwd_path,
        scratchpad=ProjectScratchpad(cwd_path, settings.scratchpad)
        if settings.scratchpad.enabled
        else None,
    )
    session.services["scratchpad"] = session.scratchpad
    if settings.mcp.enabled:
        from praxis.runtime.mcp import McpManager

        manager = McpManager(settings.mcp, cwd_path, settings.policy)
        if manager.servers:
            await manager.start()
            for tool in manager.tools():
                if cfg_allows(settings, tool.name):
                    session.tools.add(tool)
        session.services["mcp"] = manager
    if resume:
        session.load_transcript()
    client = model if model is not None else create_model(settings.model)
    return Agent(session, client, prompter)
