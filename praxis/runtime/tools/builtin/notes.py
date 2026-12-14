from __future__ import annotations

from typing import Any

from praxis.runtime.kernel.types import ToolOutput
from praxis.runtime.tools.base import Category, Tool, ToolContext, register_tool


@register_tool
class ScratchpadTool(Tool):
    name = "scratchpad"
    category = Category.META  # writes only the project's notes file
    description = (
        "Persistent project notes that survive sessions. Actions: view; add(section, text); "
        "update(section, index, text); remove(section, index); done(index) / undone(index) for "
        "Pending tasks. Sections: Objectives, Decisions, Findings, Plans, Pending tasks, Notes. "
        "Record objectives, decisions (with the reason) and important findings as you work."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "action": {"type": "string"},
            "section": {"type": "string"},
            "text": {"type": "string"},
            "index": {"type": "integer", "description": "1-based item number within the section"},
        },
        "required": ["action"],
    }

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
        pad = ctx.services.get("scratchpad")
        if pad is None:
            return ToolOutput(
                "the scratchpad is disabled (scratchpad.enabled = false)", is_error=True
            )
        action = args["action"]
        try:
            if action == "view":
                rows = []
                for name, items in pad.sections().items():
                    if items:
                        rows.append(f"## {name}")
                        rows += [
                            f"{i}. {'[x] ' if d else '[ ] ' if d is False else ''}{t}"
                            for i, (d, t) in enumerate(items, 1)
                        ]
                return ToolOutput("\n".join(rows) or "(empty)")
            if action == "add":
                added = pad.add(args.get("section", "Notes"), args.get("text", ""))
                return ToolOutput("added" if added else "already recorded; nothing changed")
            if action == "update":
                pad.update(args.get("section", ""), int(args.get("index", 0)), args.get("text", ""))
                return ToolOutput("updated")
            if action == "remove":
                return ToolOutput(
                    f"removed: {pad.remove(args.get('section', ''), int(args.get('index', 0)))}"
                )
            if action in ("done", "undone"):
                return ToolOutput(
                    f"marked {action}: {pad.set_done(int(args.get('index', 0)), action == 'done')}"
                )
            return ToolOutput(f"unknown action '{action}'", is_error=True)
        except (ValueError, TypeError) as exc:
            return ToolOutput(f"invalid arguments: {exc}", is_error=True)
        except Exception as exc:  # noqa: BLE001 - ScratchpadError and I/O problems go back to the model
            return ToolOutput(str(exc), is_error=True)
