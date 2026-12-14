"""Read-only git access. Changing git state (commit, checkout, push...) goes through
`bash`, so it is subject to the normal command permissions."""

from __future__ import annotations

import shlex
from typing import Any

from praxis.runtime.kernel.shell import run_command
from praxis.runtime.kernel.types import ToolOutput
from praxis.runtime.tools.base import Category, Tool, ToolContext, register_tool

READ_ONLY = {
    "status",
    "diff",
    "log",
    "show",
    "branch",
    "blame",
    "ls-files",
    "rev-parse",
    "remote",
    "stash list",
    "worktree list",
}
_FORBIDDEN_FLAGS = ("--output", "-o", "--exec", "--upload-pack", "-c", "--config")


@register_tool
class Git(Tool):
    name = "git"
    category = Category.READ
    description = (
        "Inspect the repository with read-only git subcommands: status, diff, log, show, branch, "
        "blame, ls-files, rev-parse, remote, 'stash list', 'worktree list'. "
        "To change git state, use bash."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "args": {"type": "string", "description": "e.g. 'log --oneline -10' or 'diff --stat'"}
        },
        "required": ["args"],
    }

    def match_target(self, args: dict[str, Any]) -> str:
        return str(args.get("args", ""))

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
        try:
            words = shlex.split(args["args"])
        except ValueError as exc:
            return ToolOutput(f"could not parse arguments: {exc}", is_error=True)
        if not words:
            return ToolOutput("give a git subcommand, e.g. 'status'", is_error=True)
        sub = " ".join(words[:2]) if " ".join(words[:2]) in READ_ONLY else words[0]
        if sub not in READ_ONLY:
            return ToolOutput(
                f"'{words[0]}' is not a read-only subcommand; use bash to change git state",
                is_error=True,
            )
        if any(w.startswith(_FORBIDDEN_FLAGS) for w in words):
            return ToolOutput(
                "that option can write files or run programs; use bash instead", is_error=True
            )
        result = await run_command(
            "git --no-pager " + shlex.join(words),
            cwd=ctx.cwd,
            timeout=60,
            max_chars=ctx.settings.tools.bash.max_output_chars,
        )
        if result.exit_code != 0:
            return ToolOutput(f"git exited {result.exit_code}\n{result.output}", is_error=True)
        return ToolOutput(result.output or "(no output)")
