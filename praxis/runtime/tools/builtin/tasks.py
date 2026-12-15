from __future__ import annotations

from typing import Any

from praxis.runtime.kernel.types import ToolOutput
from praxis.runtime.tools.base import Category, Tool, ToolContext, register_tool


@register_tool
class TaskOutput(Tool):
    name = "task_output"
    category = Category.READ
    description = "Read the latest output and status of a background task started with bash."
    input_schema = {
        "type": "object",
        "properties": {"task_id": {"type": "string"}, "tail_chars": {"type": "integer"}},
        "required": ["task_id"],
    }

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
        tasks = ctx.service("tasks")
        task = tasks.get(args["task_id"])
        if task is None:
            return ToolOutput(f"no task '{args['task_id']}'", is_error=True)
        tail = int(args.get("tail_chars") or ctx.settings.tasks.output_tail_chars)
        return ToolOutput(
            f"[{task.status}"
            + (f", exit {task.exit_code}" if task.exit_code is not None else "")
            + f"]\n{tasks.tail(task.id, tail)}"
        )


@register_tool
class TaskStop(Tool):
    name = "task_stop"
    category = Category.META  # stops only what this session started
    description = "Stop a running background task, monitor (m1, m2...) or background subagent."
    input_schema = {
        "type": "object",
        "properties": {"task_id": {"type": "string"}},
        "required": ["task_id"],
    }

    def match_target(self, args: dict[str, Any]) -> str:
        return str(args.get("task_id", ""))

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
        task_id = str(args["task_id"])
        monitors = ctx.services.get("monitors")
        if monitors is not None and task_id in monitors.monitors:
            stopped = monitors.stop(task_id)
            return ToolOutput(
                "monitor stopped" if stopped else "monitor already ended", is_error=not stopped
            )
        stop_agent = ctx.services.get("stop_subagent")
        if stop_agent is not None and await stop_agent(task_id):
            return ToolOutput("subagent stopped")
        stopped = await ctx.service("tasks").stop(task_id)
        return ToolOutput("stopped" if stopped else "no such running task", is_error=not stopped)


@register_tool
class TaskList(Tool):
    name = "task_list"
    category = Category.READ
    description = "List background tasks and their status."
    input_schema = {"type": "object", "properties": {}}

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
        rows = [f"{t.id}\t{t.status}\t{t.command[:60]}" for t in ctx.service("tasks").list()]
        monitors = ctx.services.get("monitors")
        if monitors is not None:
            rows += [
                f"{m['id']}\t{m['status']}\tmonitor: {m['command'][:50]} ({m['lines']} lines)"
                for m in monitors.monitors.values()
            ]
        for a in ctx.services.get("subagents") or []:
            if a.get("background"):
                rows.append(f"{a['id']}\t{a['status']}\tsubagent: {a['description'][:50]}")
        return ToolOutput("\n".join(rows) or "no background tasks")
