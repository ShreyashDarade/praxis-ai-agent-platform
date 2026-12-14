from __future__ import annotations

from typing import Any

from praxis.runtime.kernel.types import ToolOutput
from praxis.runtime.tools.base import Category, Tool, ToolContext, register_tool


@register_tool
class DeleteFile(Tool):
    name = "delete_file"
    category = Category.EDIT  # same permission path as edits; checkpointed, so /rewind restores it
    description = "Delete a single file (not a folder). The deletion can be undone with /rewind."
    input_schema = {
        "type": "object",
        "properties": {"path": {"type": "string"}},
        "required": ["path"],
    }

    def match_target(self, args: dict[str, Any]) -> str:
        return str(args.get("path", ""))

    def paths(self, args: dict[str, Any]) -> list[str]:
        return [str(args.get("path", ""))]

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
        path = ctx.resolve(args["path"])
        if path.is_dir():
            return ToolOutput(
                f"{path} is a folder; only single files can be deleted", is_error=True
            )
        if not path.exists():
            return ToolOutput(f"no such file: {path}", is_error=True)
        if path == ctx.cwd or path in ctx.cwd.parents:
            return ToolOutput(
                "refusing to delete the working directory or its parents", is_error=True
            )
        try:
            if ctx.checkpointer:
                ctx.checkpointer.snapshot(path)
            path.unlink()
            if ctx.checkpointer and hasattr(ctx.checkpointer, "mark_written"):
                ctx.checkpointer.mark_written(path)
        except OSError as exc:
            return ToolOutput(f"could not delete {path}: {exc.strerror or exc}", is_error=True)
        return ToolOutput(f"deleted {path} (undo with /rewind)")
