"""Monitor, the task graph, PowerShell and a persistent JavaScript REPL."""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import json
import shutil
import time
from pathlib import Path
from typing import Any

from praxis.runtime.kernel.shell import kill_tree, run_command, start_process
from praxis.runtime.kernel.types import ToolOutput
from praxis.runtime.tools.base import Category, Tool, ToolContext, register_tool
from praxis.runtime.tools.builtin.bash import tool_env

# --------------------------------------------------------------------------- Monitor

_MONITOR_IDS = itertools.count(1)
MONITOR_MAX_TIMEOUT_MS = 3_600_000


class MonitorRegistry:
    """Running monitors of one session; each stdout line becomes a notice for the model."""

    def __init__(self) -> None:
        self.monitors: dict[str, dict[str, Any]] = {}

    def stop(self, monitor_id: str) -> bool:
        mon = self.monitors.get(monitor_id)
        if not mon or mon["status"] != "running":
            return False
        mon["status"] = "stopped"
        with contextlib.suppress(Exception):
            kill_tree(mon["process"])
        return True

    async def stop_all(self) -> None:
        for mid in list(self.monitors):
            self.stop(mid)


def _monitors(ctx: ToolContext) -> MonitorRegistry:
    return ctx.services.setdefault("monitors", MonitorRegistry())


@register_tool
class Monitor(Tool):
    name = "monitor"
    category = Category.EXEC
    description = (
        "Run a command in the background and get each line it prints as an event in later "
        "steps (a log tail, a test watcher, a deploy status poll). Bounded by timeout_ms "
        "(max 1 hour) unless persistent=true, which keeps it for the session. Stop it with "
        "task_stop using the monitor id."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "command": {"type": "string"},
            "description": {"type": "string"},
            "timeout_ms": {"type": "integer", "description": "default 600000 (10 minutes)"},
            "persistent": {"type": "boolean"},
            "filter": {"type": "string", "description": "only report lines containing this"},
        },
        "required": ["command"],
    }

    def match_target(self, args: dict[str, Any]) -> str:
        return str(args.get("command", ""))

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
        tasks = ctx.service("tasks")
        registry = _monitors(ctx)
        command = str(args["command"])
        persistent = bool(args.get("persistent"))
        timeout_ms = min(int(args.get("timeout_ms") or 600_000), MONITOR_MAX_TIMEOUT_MS)
        needle = args.get("filter") or None
        mid = f"m{next(_MONITOR_IDS)}"
        process = await start_process(
            command, cwd=ctx.cwd, env=tool_env(ctx), shell=ctx.settings.tools.bash.shell
        )
        mon = {
            "id": mid,
            "command": command,
            "description": args.get("description", ""),
            "status": "running",
            "lines": 0,
            "started": time.time(),
            "persistent": persistent,
            "process": process,
            "recent": [],
        }
        registry.monitors[mid] = mon
        wake = ctx.services.get("monitor_wake")

        async def pump() -> None:
            assert process.stdout is not None
            deadline = None if persistent else time.monotonic() + timeout_ms / 1000
            try:
                while True:
                    remaining = None if deadline is None else deadline - time.monotonic()
                    if remaining is not None and remaining <= 0:
                        mon["status"] = "timed_out"
                        kill_tree(process)
                        break
                    try:
                        raw = await asyncio.wait_for(process.stdout.readline(), timeout=remaining)
                    except TimeoutError:
                        continue
                    if not raw:
                        break
                    line = raw.decode("utf-8", errors="replace").rstrip()
                    if not line or (needle and needle not in line):
                        continue
                    mon["lines"] += 1
                    mon["recent"] = (mon["recent"] + [line])[-50:]
                    tasks.notify(f"monitor {mid}: {line[:500]}")
                    if wake is not None:
                        wake(mid, line)
            finally:
                code = await process.wait()
                if mon["status"] == "running":
                    mon["status"] = "exited"
                tasks.notify(f"monitor {mid} ended ({mon['status']}, exit {code})")

        mon["task"] = asyncio.create_task(pump())
        span = "for the session" if persistent else f"for up to {timeout_ms // 1000}s"
        return ToolOutput(
            f"monitor {mid} started {span}; its lines arrive as notices. Stop it with "
            f"task_stop task_id={mid}.",
            metadata={"monitor_id": mid},
        )


# --------------------------------------------------------------------------- task graph

STATUSES = ("pending", "in_progress", "completed", "deleted")


class TaskGraph:
    """Persistent work items with dependencies, kept in the session folder."""

    def __init__(self, path: Path) -> None:
        self.path = path
        try:
            self.items: dict[str, dict[str, Any]] = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.items = {}

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.items, indent=2), encoding="utf-8")

    def next_id(self) -> str:
        n = 1 + max((int(k) for k in self.items if k.isdigit()), default=0)
        return str(n)

    def blocked(self, item: dict[str, Any]) -> list[str]:
        return [
            b
            for b in item.get("blocked_by", [])
            if self.items.get(b, {}).get("status") not in ("completed", "deleted")
        ]

    def view(self, item: dict[str, Any]) -> str:
        waits = self.blocked(item)
        extra = f" (waiting on {', '.join(waits)})" if waits else ""
        owner = f" @{item['owner']}" if item.get("owner") else ""
        return f"#{item['id']} [{item['status']}]{owner} {item['subject']}{extra}"


def _graph(ctx: ToolContext) -> TaskGraph:
    graph = ctx.services.get("task_graph")
    if graph is None:
        directory = ctx.services.get("session_dir") or ctx.scratch_dir
        graph = TaskGraph(Path(directory) / "taskgraph.json")
        ctx.services["task_graph"] = graph
    return graph


def _fire(ctx: ToolContext, event: str, payload: dict[str, Any]) -> None:
    fire = ctx.services.get("fire_hook")
    if fire:
        fire(event, payload)


@register_tool
class TaskCreate(Tool):
    name = "task_create"
    category = Category.META
    description = (
        "Add a work item to the session's task graph (larger, longer-lived than todo_write): "
        "a subject, optional description, owner and blocked_by ids."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "subject": {"type": "string"},
            "description": {"type": "string"},
            "owner": {"type": "string"},
            "blocked_by": {"type": "array", "items": {"type": "string"}},
            "metadata": {"type": "object"},
        },
        "required": ["subject"],
    }

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
        graph = _graph(ctx)
        missing = [b for b in args.get("blocked_by", []) if b not in graph.items]
        if missing:
            return ToolOutput(f"unknown task id(s) in blocked_by: {missing}", is_error=True)
        tid = graph.next_id()
        now = time.strftime("%Y-%m-%dT%H:%M:%S")
        item = {
            "id": tid,
            "subject": str(args["subject"]),
            "description": str(args.get("description", "")),
            "status": "pending",
            "owner": args.get("owner") or "",
            "blocked_by": list(args.get("blocked_by", [])),
            "blocks": [],
            "metadata": args.get("metadata") or {},
            "created": now,
            "updated": now,
        }
        for b in item["blocked_by"]:
            graph.items[b].setdefault("blocks", []).append(tid)
        graph.items[tid] = item
        graph.save()
        _fire(ctx, "task_created", {"name": item["subject"], "task_id": tid, "graph": True})
        return ToolOutput(f"created {graph.view(item)}", metadata={"task": item})


@register_tool
class TaskGet(Tool):
    name = "task_get"
    category = Category.READ
    description = "Show one task-graph item with its description, dependencies and metadata."
    input_schema = {
        "type": "object",
        "properties": {"task_id": {"type": "string"}},
        "required": ["task_id"],
    }

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
        graph = _graph(ctx)
        item = graph.items.get(str(args["task_id"]))
        if item is None:
            return ToolOutput(f"no task #{args['task_id']}", is_error=True)
        return ToolOutput(json.dumps(item, indent=2), metadata={"task": item})


@register_tool
class TaskUpdate(Tool):
    name = "task_update"
    category = Category.META
    description = (
        "Update a task-graph item: status (pending, in_progress, completed, deleted), owner, "
        "subject, description, add_blocked_by / add_blocks ids, metadata."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "task_id": {"type": "string"},
            "status": {"type": "string", "enum": list(STATUSES)},
            "owner": {"type": "string"},
            "subject": {"type": "string"},
            "description": {"type": "string"},
            "add_blocked_by": {"type": "array", "items": {"type": "string"}},
            "add_blocks": {"type": "array", "items": {"type": "string"}},
            "metadata": {"type": "object"},
        },
        "required": ["task_id"],
    }

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
        graph = _graph(ctx)
        tid = str(args["task_id"])
        item = graph.items.get(tid)
        if item is None:
            return ToolOutput(f"no task #{tid}", is_error=True)
        status = args.get("status")
        if status and status not in STATUSES:
            return ToolOutput(f"status must be one of {STATUSES}", is_error=True)
        if status == "in_progress" and graph.blocked(item):
            return ToolOutput(
                f"#{tid} is still waiting on {graph.blocked(item)}; finish those first",
                is_error=True,
            )
        for other in args.get("add_blocked_by", []):
            if other not in graph.items or other == tid:
                return ToolOutput(f"cannot depend on '{other}'", is_error=True)
            item.setdefault("blocked_by", []).append(other)
            graph.items[other].setdefault("blocks", []).append(tid)
        for other in args.get("add_blocks", []):
            if other not in graph.items or other == tid:
                return ToolOutput(f"cannot block '{other}'", is_error=True)
            item.setdefault("blocks", []).append(other)
            graph.items[other].setdefault("blocked_by", []).append(tid)
        for key in ("owner", "subject", "description"):
            if key in args:
                item[key] = str(args[key])
        if args.get("metadata"):
            item.setdefault("metadata", {}).update(args["metadata"])
        was = item["status"]
        if status:
            item["status"] = status
        item["updated"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        graph.save()
        unblocked = []
        if status == "completed" and was != "completed":
            _fire(ctx, "task_completed", {"name": item["subject"], "task_id": tid, "graph": True})
            unblocked = [
                graph.items[b]["id"]
                for b in item.get("blocks", [])
                if b in graph.items and not graph.blocked(graph.items[b])
            ]
        note = f"; now unblocked: {', '.join('#' + u for u in unblocked)}" if unblocked else ""
        return ToolOutput(f"updated {graph.view(item)}{note}", metadata={"task": item})


@register_tool
class TaskGraphList(Tool):
    name = "task_graph"
    category = Category.READ
    description = "List the task graph: every item with status, owner and what it waits on."
    input_schema = {
        "type": "object",
        "properties": {"include_deleted": {"type": "boolean"}},
    }

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
        graph = _graph(ctx)
        rows = [
            graph.view(i)
            for i in graph.items.values()
            if args.get("include_deleted") or i["status"] != "deleted"
        ]
        return ToolOutput(
            "\n".join(rows) or "the task graph is empty",
            metadata={"tasks": list(graph.items.values())},
        )


# --------------------------------------------------------------------------- PowerShell


def _powershell() -> str | None:
    return shutil.which("pwsh") or shutil.which("powershell")


@register_tool
class PowerShell(Tool):
    name = "powershell"
    category = Category.EXEC
    description = (
        "Run a PowerShell script (pwsh, else Windows PowerShell) in the working directory. "
        "Use it for Windows administration, .NET and cmdlets; use bash for everything else."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "command": {"type": "string"},
            "timeout_seconds": {"type": "integer"},
        },
        "required": ["command"],
    }

    def match_target(self, args: dict[str, Any]) -> str:
        return str(args.get("command", ""))

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
        exe = _powershell()
        if exe is None:
            return ToolOutput("PowerShell is not installed (pwsh or powershell)", is_error=True)
        cfg = ctx.settings.tools.bash
        timeout = min(
            int(args.get("timeout_seconds") or cfg.timeout_seconds), cfg.max_timeout_seconds
        )
        script = "$ProgressPreference = 'SilentlyContinue'\n" + str(args["command"])
        import base64

        encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
        line = f'"{exe}" -NoProfile -NonInteractive -EncodedCommand {encoded}'
        result = await run_command(
            line,
            cwd=ctx.cwd,
            env=tool_env(ctx),
            shell="cmd" if _is_windows() else "auto",
            timeout=timeout,
            max_chars=cfg.max_output_chars,
        )
        if result.timed_out:
            return ToolOutput(f"script timed out after {timeout}s and was killed", is_error=True)
        body = _strip_clixml(result.output) or "(no output)"
        if result.exit_code != 0:
            return ToolOutput(f"exit code {result.exit_code}\n{body}", is_error=True)
        return ToolOutput(body)


def _strip_clixml(text: str) -> str:
    """PowerShell writes progress/error records as CLIXML when stderr is redirected."""
    import re

    text = re.sub(r"#< CLIXML\s*", "", text)
    errors = re.findall(r'<S S="Error">(.*?)</S>', text)
    text = re.sub(r"<Objs[\s\S]*?</Objs>", "", text).strip()
    if errors:
        text += "\n" + "".join(e.replace("_x000D__x000A_", "\n") for e in errors).strip()
    return text.strip()


def _is_windows() -> bool:
    import os

    return os.name == "nt"


# --------------------------------------------------------------------------- JavaScript REPL

_REPL_JS = r"""
const vm = require('vm'); const util = require('util'); const readline = require('readline');
const ctx = vm.createContext({ require, process, Buffer, setTimeout, clearTimeout,
  setInterval, clearInterval, URL, TextEncoder, TextDecoder, fetch: globalThis.fetch });
const rl = readline.createInterface({ input: process.stdin });
rl.on('line', async (raw) => {
  let req; try { req = JSON.parse(raw); } catch { return; }
  const out = [];
  const show = (x) => typeof x === 'string' ? x : util.inspect(x, { depth: 4 });
  const log = (...a) => out.push(a.map(show).join(' '));
  ctx.console = { log, info: log, warn: log, error: log, debug: log };
  let result, error = null;
  try {
    let value;
    try { value = vm.runInContext(req.code, ctx, { timeout: req.timeout_ms }); }
    catch (e) {
      if (!e || e.name !== 'SyntaxError' || !/await|return/.test(req.code)) throw e;
      const wrapped = '(async () => {' + req.code + '\n})()';
      value = vm.runInContext(wrapped, ctx, { timeout: req.timeout_ms });
    }
    if (value && typeof value.then === 'function') value = await value;
    result = value === undefined ? undefined : util.inspect(value, { depth: 4 });
  } catch (e) { error = (e && e.stack) ? e.stack.split('\n').slice(0, 6).join('\n') : String(e); }
  process.stdout.write(JSON.stringify({ id: req.id, out, result, error }) + '\n');
});
"""


class JsRepl:
    def __init__(self, process: asyncio.subprocess.Process) -> None:
        self.process = process
        self.ids = itertools.count(1)
        self.lock = asyncio.Lock()

    async def eval(self, code: str, timeout_s: float) -> dict[str, Any]:
        async with self.lock:
            rid = next(self.ids)
            assert self.process.stdin and self.process.stdout
            payload = {"id": rid, "code": code, "timeout_ms": int(timeout_s * 1000)}
            self.process.stdin.write((json.dumps(payload) + "\n").encode())
            await self.process.stdin.drain()
            while True:
                raw = await asyncio.wait_for(self.process.stdout.readline(), timeout_s + 5)
                if not raw:
                    raise RuntimeError("the JavaScript REPL exited")
                with contextlib.suppress(ValueError):
                    data = json.loads(raw)
                    if data.get("id") == rid:
                        return data

    async def close(self) -> None:
        with contextlib.suppress(Exception):
            kill_tree(self.process)


@register_tool
class Repl(Tool):
    name = "repl"
    category = Category.EXEC
    description = (
        "Evaluate JavaScript in a persistent Node.js context: variables and functions stay "
        "defined between calls, top-level await works, console output is captured, require() "
        "is available. Good for quick computation, JSON wrangling and API experiments."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "code": {"type": "string"},
            "timeout_seconds": {"type": "integer", "description": "default 30"},
            "reset": {"type": "boolean", "description": "start a fresh context first"},
        },
        "required": ["code"],
    }

    def match_target(self, args: dict[str, Any]) -> str:
        return str(args.get("code", ""))[:200]

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
        node = shutil.which("node")
        if node is None:
            return ToolOutput("Node.js is not installed", is_error=True)
        repl: JsRepl | None = ctx.services.get("js_repl")
        if args.get("reset") and repl:
            await repl.close()
            repl = None
        if repl is None or repl.process.returncode is not None:
            script = Path(ctx.scratch_dir) / "praxis_repl.js"
            script.write_text(_REPL_JS, encoding="utf-8")
            process = await asyncio.create_subprocess_exec(
                node,
                str(script),
                cwd=str(ctx.cwd),
                env=tool_env(ctx),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            repl = JsRepl(process)
            ctx.services["js_repl"] = repl
        timeout = float(args.get("timeout_seconds") or 30)
        try:
            data = await repl.eval(str(args["code"]), timeout)
        except (TimeoutError, RuntimeError) as exc:
            await repl.close()
            ctx.services.pop("js_repl", None)
            return ToolOutput(
                f"the REPL stopped: {exc or 'timed out'}; it restarts on the next call",
                is_error=True,
            )
        lines = list(data.get("out") or [])
        if data.get("error"):
            return ToolOutput("\n".join([*lines, data["error"]]), is_error=True)
        if data.get("result") is not None:
            lines.append(f"=> {data['result']}")
        return ToolOutput("\n".join(lines) or "(no output)")
