"""Subagents: child agents with a fresh context, run in the foreground or the background.

Types come from built-ins (general-purpose, explore, plan) and from markdown files in
`.praxis/agents/` (project) and `<home>/agents/` (user):

    ---
    name: reviewer
    description: Reviews a diff for bugs
    tools: read_file, grep, glob        # optional allow-list
    disallowed_tools: bash              # optional
    model: gpt-6-luna                   # optional
    read_only: true                     # optional (default false)
    ---
    You review code changes. ...        # appended to the child's system prompt

A named background agent keeps running after its first task and takes further messages
(send_message); several form a team (team_create). Each record keeps tool statistics and
a short transcript for the agent map.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from praxis.runtime.skills import parse_frontmatter

if TYPE_CHECKING:
    from praxis.runtime.agent.loop import Agent

# Tools a child never gets: it cannot spawn agents, ask the user or change plan mode.
CHILD_DENY = {
    "agent",
    "ask_user_question",
    "enter_plan_mode",
    "team_create",
    "team_delete",
    "workflow",
}
READ_ONLY_TOOLS = {
    "read_file",
    "glob",
    "grep",
    "web_fetch",
    "web_search",
    "notebook_read",
    "task_output",
    "task_list",
    "task_get",
    "task_graph",
    "mcp_list_resources",
    "mcp_read_resource",
    "tool_search",
    "scratchpad",
}


@dataclass
class AgentType:
    name: str
    description: str
    prompt: str = ""
    tools: list[str] | None = None
    disallowed: list[str] = field(default_factory=list)
    model: str | None = None
    read_only: bool = False
    source: str = "built-in"


BUILT_IN = {
    "general-purpose": AgentType(
        "general-purpose",
        "Research and multi-step tasks with the parent's tools and permission rules.",
    ),
    "explore": AgentType(
        "explore",
        "Read-only search across many files; returns conclusions, not file dumps.",
        prompt="You are an explorer. Search and read to answer the question; report findings "
        "with file paths and line numbers. Do not change anything.",
        read_only=True,
    ),
    "plan": AgentType(
        "plan",
        "Read-only architect: studies the code and returns a step-by-step plan.",
        prompt="You are a software architect. Study the relevant code, then return a concrete "
        "step-by-step implementation plan naming files and trade-offs. Do not change anything.",
        read_only=True,
    ),
}


def load_agent_types(cwd: Path, home: Path) -> dict[str, AgentType]:
    found = dict(BUILT_IN)
    for source, folder in (("user", home / "agents"), ("project", cwd / ".praxis" / "agents")):
        if not folder.is_dir():
            continue
        for path in sorted(folder.glob("*.md")):
            try:
                meta, body = parse_frontmatter(path.read_text(encoding="utf-8"))
            except OSError:
                continue
            name = str(meta.get("name") or path.stem)

            def as_list(value: Any) -> list[str] | None:
                if value is None:
                    return None
                items = value if isinstance(value, list) else str(value).split(",")
                return [str(i).strip() for i in items if str(i).strip()]

            found[name] = AgentType(
                name=name,
                description=str(meta.get("description", "")),
                prompt=body.strip(),
                tools=as_list(meta.get("tools")),
                disallowed=as_list(meta.get("disallowed_tools")) or [],
                model=meta.get("model"),
                read_only=bool(meta.get("read_only", False)),
                source=source,
            )
    return found


def _stats() -> dict[str, int]:
    return {"reads": 0, "searches": 0, "bash": 0, "edits": 0, "lines_added": 0, "lines_removed": 0}


class SubagentManager:
    def __init__(self, parent: Agent) -> None:
        self.parent = parent
        self.records: list[dict[str, Any]] = parent.session.services.setdefault("subagents", [])
        self.live: dict[str, dict[str, Any]] = {}  # id -> {child, task, mailbox}

    @property
    def session(self):
        return self.parent.session

    def types(self) -> dict[str, AgentType]:
        s = self.session
        return load_agent_types(s.original_cwd or s.cwd, Path(s.home))

    def find(self, key: str) -> dict[str, Any] | None:
        for r in self.records:
            if r["id"] == key or (r.get("name") and r["name"] == key):
                return r
        return None

    # -- spawning --------------------------------------------------------------- #

    async def spawn(
        self,
        description: str,
        prompt: str,
        *,
        read_only: bool | None = None,
        subagent_type: str | None = None,
        model: str | None = None,
        background: bool = False,
        name: str | None = None,
        isolation: str | None = None,
        team: str | None = None,
        from_hook: bool = False,
    ) -> dict[str, Any]:
        s = self.session
        kind = self.types().get(subagent_type or "general-purpose")
        if kind is None:
            return {
                "error": f"unknown subagent_type '{subagent_type}'; known: "
                + ", ".join(sorted(self.types())),
                "status": "failed",
            }
        if name and self.find(name) and self.find(name)["status"] in ("running", "idle"):
            return {"error": f"an agent named '{name}' is already running", "status": "failed"}
        ro = kind.read_only if read_only is None else read_only
        record: dict[str, Any] = {
            "id": uuid.uuid4().hex[:8],
            "name": name or "",
            "team": team or "",
            "description": description,
            "type": kind.name,
            "read_only": ro,
            "background": background,
            "model": model or kind.model or "",
            "status": "running",
            "tools": 0,
            "last_tool": "",
            "stats": _stats(),
            "started_at": time.time(),
            "ended_at": None,
            "report": "",
            "error": None,
            "worktree": None,
            "transcript": [],
        }
        if not from_hook:
            start = await s.hooks.run(
                "subagent_start",
                {
                    "name": name or description,
                    "prompt": prompt[:4000],
                    "read_only": ro,
                    "type": kind.name,
                },
            )
            if start.blocked:
                record.update(status="blocked", error=start.reason or "blocked by a hook")
                return dict(record)
            self.records.append(record)
        s.emit(
            "subagent_start",
            id=record["id"],
            description=description,
            read_only=ro,
            name=record["name"],
            type=kind.name,
            background=background,
            team=record["team"],
        )
        try:
            child = await self._build_child(kind, ro, model, isolation, record)
        except Exception as exc:  # noqa: BLE001
            record.update(status="failed", error=str(exc), ended_at=time.time())
            s.emit("subagent_end", id=record["id"], status="failed", tools=0, report="")
            return dict(record)
        mailbox: asyncio.Queue = asyncio.Queue()
        self.live[record["id"]] = {"child": child, "mailbox": mailbox, "task": None}
        if background:
            task = asyncio.create_task(self._lifetime(record, child, prompt, mailbox, from_hook))
            self.live[record["id"]]["task"] = task
            return {
                **record,
                "report": "",
                "note": "running in the background; its report "
                "arrives as a notice. Message it with send_message.",
            }
        await self._lifetime(record, child, prompt, mailbox, from_hook)
        return dict(record)

    async def _build_child(
        self,
        kind: AgentType,
        ro: bool,
        model: str | None,
        isolation: str | None,
        record: dict[str, Any],
    ):
        from praxis.runtime.agent.factory import build_agent
        from praxis.runtime.models.factory import create_model

        s = self.session
        deny = set(s.settings.tools.disabled) | CHILD_DENY | set(kind.disallowed)
        enabled = kind.tools  # None = every tool the parent has; read-only mode limits changes
        tools = s.settings.tools.model_copy(update={"disabled": sorted(deny), "enabled": enabled})
        agent_cfg = s.settings.agent
        if kind.prompt:
            extra = (agent_cfg.system_prompt_append or "") + "\n\n" + kind.prompt
            agent_cfg = agent_cfg.model_copy(update={"system_prompt_append": extra.strip()})
        settings = s.settings.model_copy(update={"tools": tools, "agent": agent_cfg})
        wanted = model or kind.model
        client = self.parent.model
        if wanted and s.settings.model.provider != "scripted":
            updated = s.settings.model.model_copy(update={"name": wanted})
            client = create_model(updated)
            settings = settings.model_copy(update={"model": updated})
        mode = "read_only" if ro else s.permissions.mode
        if mode in ("plan", "bypass"):
            mode = "default"
        cwd = s.cwd
        if isolation == "worktree":
            if s.worktrees is None:
                raise RuntimeError("worktree isolation needs a git repository")
            info = await s.worktrees.create(f"agent-{record['id']}")
            record["worktree"] = {"name": info.name, "branch": info.branch, "path": str(info.path)}
            cwd = info.path
        child = await build_agent(
            settings, cwd, model=client, prompter=self.parent.prompter, mode=mode
        )
        child.session.services["parent_session"] = s.id
        child.session.services["agent_name"] = record["name"] or record["id"]
        child.session.services["send_to_parent"] = lambda text, rid=record["id"]: self._from_child(
            rid, text
        )
        return child

    def _from_child(self, rid: str, text: str) -> None:
        rec = self.find(rid) or {}
        label = rec.get("name") or rid
        self.session.tasks.notify(f"message from agent {label}: {text[:2000]}")
        self.session.emit("agent_message", id=rid, name=label, text=text[:4000])

    async def _run_one(self, record: dict[str, Any], child, prompt: str) -> None:
        s = self.session
        before_in = child.session.usage.input_tokens
        before_out = child.session.usage.output_tokens
        record["transcript"].append({"role": "user", "text": prompt[:4000]})
        async for event in child.handle_input(prompt):
            if event.kind == "tool_start":
                record["tools"] += 1
                tool = str(event.data.get("name", ""))
                record["last_tool"] = tool
                self._count(record["stats"], tool, event.data.get("input") or {})
                s.emit("subagent_progress", id=record["id"], tools=record["tools"], last_tool=tool)
            elif event.kind == "assistant_message" and event.data.get("text"):
                record["report"] = event.data["text"]
                record["transcript"].append(
                    {"role": "assistant", "text": event.data["text"][:4000]}
                )
            elif event.kind == "error":
                record["error"] = str(event.data.get("message", "failed"))
        s.usage.input_tokens += child.session.usage.input_tokens - before_in
        s.usage.output_tokens += child.session.usage.output_tokens - before_out
        del record["transcript"][:-40]

    @staticmethod
    def _count(stats: dict[str, int], tool: str, args: dict[str, Any]) -> None:
        if tool in ("read_file", "notebook_read", "web_fetch"):
            stats["reads"] += 1
        elif tool in ("glob", "grep", "web_search"):
            stats["searches"] += 1
        elif tool in ("bash", "powershell"):
            stats["bash"] += 1
        elif tool in ("write_file", "edit_file", "delete_file", "notebook_edit"):
            stats["edits"] += 1
            new = str(args.get("content") or args.get("new_string") or "")
            old = str(args.get("old_string") or "")
            stats["lines_added"] += new.count("\n") + (1 if new else 0)
            stats["lines_removed"] += old.count("\n") + (1 if old else 0)

    async def _lifetime(self, record, child, prompt, mailbox: asyncio.Queue, from_hook) -> None:
        s = self.session
        try:
            await self._run_one(record, child, prompt)
            if record["background"]:
                label = record["name"] or record["id"]
                s.tasks.notify(
                    f"subagent {label} ({record['description']}) finished: "
                    f"{(record['report'] or record['error'] or '')[:1500]}"
                )
            while record["name"] and record["background"] and not record["error"]:
                # A named agent stays available for messages until stopped.
                record["status"] = "idle"
                s.emit(
                    "subagent_progress", id=record["id"], tools=record["tools"], last_tool="idle"
                )
                if not from_hook:
                    await s.hooks.run(
                        "teammate_idle", {"name": record["name"], "team": record["team"]}
                    )
                message = await mailbox.get()
                if message is None:
                    break
                record["status"] = "running"
                await self._run_one(record, child, message)
                s.tasks.notify(f"agent {record['name']} replied: {record['report'][:1500]}")
        except asyncio.CancelledError:
            record["status"] = "cancelled"
        except Exception as exc:  # noqa: BLE001 - report the failure, never crash the parent
            record["error"] = str(exc)
        finally:
            await self._finish(record, child, from_hook)

    async def _finish(self, record, child, from_hook) -> None:
        s = self.session
        self.live.pop(record["id"], None)
        if record["status"] in ("running", "idle"):
            record["status"] = "failed" if record["error"] else "completed"
        record["ended_at"] = time.time()
        with contextlib.suppress(BaseException):
            await asyncio.shield(child.close())
        wt = record.get("worktree")
        if wt and s.worktrees is not None:
            from praxis.runtime.kernel.shell import run_command

            status = await run_command("git status --porcelain", cwd=Path(wt["path"]), timeout=30)
            if status.exit_code == 0 and not status.output.strip():
                with contextlib.suppress(Exception):
                    await s.worktrees.remove(wt["name"], force=True)
                wt["kept"] = False
            else:
                wt["kept"] = True
                record["report"] += (
                    f"\n\n[changes kept in worktree {wt['path']} on branch {wt['branch']}]"
                )
        if not from_hook:
            with contextlib.suppress(Exception):
                await s.hooks.run(
                    "subagent_stop",
                    {
                        "name": record["name"] or record["description"],
                        "status": record["status"],
                        "tools": record["tools"],
                        "report": record["report"][:4000],
                    },
                )
        s.emit(
            "subagent_end",
            id=record["id"],
            status=record["status"],
            tools=record["tools"],
            report=record["report"][:2000],
            stats=record["stats"],
        )

    # -- control ---------------------------------------------------------------- #

    async def send(self, to: str, message: str) -> str:
        record = self.find(to)
        if record is None:
            return f"no agent '{to}'"
        live = self.live.get(record["id"])
        if live is None or not record["background"]:
            return f"agent '{to}' is {record['status']} and cannot take messages"
        await live["mailbox"].put(message)
        return f"message queued for {record['name'] or record['id']} ({record['status']})"

    async def stop(self, key: str) -> bool:
        record = self.find(key)
        if record is None:
            return False
        live = self.live.get(record["id"])
        if live is None:
            return False
        await live["mailbox"].put(None)  # an idle agent ends on its own
        task = live.get("task")
        if task and not task.done():
            done, _ = await asyncio.wait({task}, timeout=2)
            if not done:  # busy mid-turn: cancel it
                task.cancel()
                await asyncio.wait({task}, timeout=5)
        record["status"] = (
            "stopped" if record["status"] in ("running", "idle") else record["status"]
        )
        return True

    async def stop_all(self) -> None:
        for rid in list(self.live):
            await self.stop(rid)
