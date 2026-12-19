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
        if cfg.sandbox == "wsl":
            return await _run_sandboxed(command, ctx, timeout)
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


async def _run_sandboxed(command: str, ctx: ToolContext, timeout: float) -> ToolOutput:
    """Runs the command in the praxis-sandbox VM (see praxis.runtime.sandbox.wsl)."""
    import asyncio
    from pathlib import Path

    from praxis.runtime.kernel.shell import kill_tree
    from praxis.runtime.sandbox import wsl

    cfg = ctx.settings.tools.bash
    if not ctx.services.get("sandbox_ready"):
        try:
            await asyncio.to_thread(
                wsl.ensure_ready, cfg.sandbox_distro, cfg.sandbox_allowed_domains
            )
        except Exception as exc:  # noqa: BLE001 - refuse rather than run unfenced
            return ToolOutput(
                f"the sandbox is not available, so the command did not run: {exc}", is_error=True
            )
        ctx.services["sandbox_ready"] = True
    argv = wsl.build_argv(
        command,
        ctx.cwd,
        distro=cfg.sandbox_distro,
        network=cfg.sandbox_network,
        extra_dirs=[Path(d) for d in ctx.settings.permissions.additional_dirs],
        mask_globs=cfg.sandbox_mask_globs,
    )
    proc = await asyncio.create_subprocess_exec(
        *argv,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        stdin=asyncio.subprocess.DEVNULL,
    )
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except TimeoutError:
        kill_tree(proc)
        return ToolOutput(f"command timed out after {timeout}s and was killed", is_error=True)
    text = out.decode("utf-8", errors="replace")[: cfg.max_output_chars] or "(no output)"
    meta = {
        "exit_code": proc.returncode,
        "sandbox": cfg.sandbox_distro,
        "network": cfg.sandbox_network,
    }
    if proc.returncode != 0:
        return ToolOutput(f"exit code {proc.returncode}\n{text}", is_error=True, metadata=meta)
    return ToolOutput(text, metadata=meta)

