from __future__ import annotations

import os
from typing import Any

from praxis.runtime.kernel.shell import run_command
from praxis.runtime.kernel.types import ToolOutput
from praxis.runtime.tools.base import Category, Tool, ToolContext, register_tool


def tool_env(ctx: ToolContext) -> dict[str, str]:
    env = dict(os.environ)
    env["PRAXIS_SCRATCH_DIR"] = str(ctx.scratch_dir)
    env["PRAXIS_SESSION_ID"] = ctx.session_id
    return env


@register_tool
class Bash(Tool):
    name = "bash"
    category = Category.EXEC
    description = (
        "Run a shell command in the working directory. Use run_in_background for long "
        "processes (servers, watchers); read them later with task_output. The env var "
        "$PRAXIS_SCRATCH_DIR is a private folder for temporary files and scripts."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "command": {"type": "string"},
            "timeout_seconds": {"type": "integer"},
            "run_in_background": {"type": "boolean"},
            "description": {"type": "string", "description": "what this command does, briefly"},
        },
        "required": ["command"],
    }

    def match_target(self, args: dict[str, Any]) -> str:
        return str(args.get("command", ""))

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
        cfg = ctx.settings.tools.bash
        command = args["command"]
        if not command.strip():
            return ToolOutput("command must not be empty", is_error=True)
        try:
            raw_timeout = args.get("timeout_seconds")
            requested = cfg.timeout_seconds if raw_timeout is None else int(raw_timeout)
        except (TypeError, ValueError):
            return ToolOutput("timeout_seconds must be an integer", is_error=True)
        if requested < 1:
            return ToolOutput("timeout_seconds must be at least 1", is_error=True)
        if args.get("run_in_background"):
            task = await ctx.service("tasks").start_shell(
                command,
                cwd=ctx.cwd,
                env=tool_env(ctx),
                shell=cfg.shell,
                description=args.get("description", ""),
            )
            return ToolOutput(
                f"started background task {task.id}; read it with task_output, "
                "stop it with task_stop",
                metadata={"task_id": task.id},
            )
        timeout = min(requested, cfg.max_timeout_seconds)
        result = await run_command(
            command,
            cwd=ctx.cwd,
            env=tool_env(ctx),
            shell=cfg.shell,
            timeout=timeout,
            max_chars=cfg.max_output_chars,
        )
        if result.timed_out:
            return ToolOutput(f"command timed out after {timeout}s and was killed", is_error=True)
        body = result.output or "(no output)"
        if result.exit_code != 0:
            return ToolOutput(
                f"exit code {result.exit_code}\n{body}",
                is_error=True,
                metadata={"exit_code": result.exit_code},
            )
        return ToolOutput(body, metadata={"exit_code": 0})
