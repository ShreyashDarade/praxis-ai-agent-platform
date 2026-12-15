from __future__ import annotations

from typing import Any

from praxis.runtime.kernel.types import ToolOutput
from praxis.runtime.tools.base import Category, Tool, ToolContext, register_tool


@register_tool
class EnterWorktree(Tool):
    name = "enter_worktree"
    category = Category.EXEC
    description = (
        "Create an isolated git worktree on a new branch and switch the session into it, "
        "so risky or parallel changes do not touch the main checkout."
    )
    input_schema = {
        "type": "object",
        "properties": {"name": {"type": "string"}},
        "required": ["name"],
    }

    def match_target(self, args: dict[str, Any]) -> str:
        return str(args.get("name", ""))

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
        info = await ctx.service("worktrees").create(args["name"])
        fire = ctx.services.get("fire_hook")
        if fire:
            fire("worktree_create", {"name": args["name"], "path": str(info.path)})
        ctx.service("switch_cwd")(info.path)
        return ToolOutput(
            f"created worktree {info.name} on branch {info.branch} at {info.path}; "
            "the working directory is now the worktree"
        )


@register_tool
class ExitWorktree(Tool):
    name = "exit_worktree"
    category = Category.EXEC
    description = "Switch back to the original checkout; optionally delete the worktree."
    input_schema = {
        "type": "object",
        "properties": {"name": {"type": "string"}, "remove": {"type": "boolean"}},
        "required": ["name"],
    }

    def match_target(self, args: dict[str, Any]) -> str:
        return str(args.get("name", ""))

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
        ctx.service("switch_cwd")(ctx.service("worktrees").repo_root)
        if args.get("remove"):
            await ctx.service("worktrees").remove(args["name"], force=True)
            fire = ctx.services.get("fire_hook")
            if fire:
                fire("worktree_remove", {"name": args["name"]})
            return ToolOutput(f"left and removed worktree {args['name']}")
        return ToolOutput(f"left worktree {args['name']} (kept on disk)")
