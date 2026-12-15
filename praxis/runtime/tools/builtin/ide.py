"""Tools that ask the connected editor (VS Code through `praxis code serve --stdio`).

They are not registered globally: the stdio server adds them to a session only when the
client said it is an IDE, so web and terminal sessions never see them.
"""

from __future__ import annotations

import json
from typing import Any

from praxis.runtime.kernel.errors import ToolError
from praxis.runtime.kernel.types import ToolOutput
from praxis.runtime.tools.base import Category, Tool, ToolContext


async def _ask(ctx: ToolContext, method: str, params: dict[str, Any]) -> Any:
    ide = ctx.services.get("ide")
    if ide is None:
        raise ToolError("no editor is connected to this session")
    try:
        return await ide.request(method, params)
    except TimeoutError:
        raise ToolError("the editor did not answer") from None
    except RuntimeError as exc:
        raise ToolError(str(exc)) from None


class IdeDiagnostics(Tool):
    name = "ide_diagnostics"
    category = Category.READ
    description = (
        "Errors and warnings the editor's language servers report (type errors, lint), for "
        "one file or the whole workspace. Use it after edits to check your work."
    )
    input_schema = {"type": "object", "properties": {"path": {"type": "string"}}}

    def match_target(self, args: dict[str, Any]) -> str:
        return str(args.get("path", ""))

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
        path = str(ctx.resolve(args["path"])) if args.get("path") else None
        result = await _ask(ctx, "ide/getDiagnostics", {"path": path})
        items = result if isinstance(result, list) else []
        if not items:
            return ToolOutput("no problems reported")
        rows = [
            f"{d.get('file')}:{d.get('line')}:{d.get('column', 1)} {d.get('severity')}: "
            f"{d.get('message')}" + (f" [{d.get('source')}]" if d.get("source") else "")
            for d in items[:200]
        ]
        return ToolOutput("\n".join(rows))


class IdeSelection(Tool):
    name = "ide_selection"
    category = Category.READ
    description = "The file open in the editor and the text the person has selected in it."
    input_schema = {"type": "object", "properties": {}}

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
        result = await _ask(ctx, "ide/getSelection", {})
        return ToolOutput(json.dumps(result, indent=2) if result else "nothing is open")


class IdeOpenFile(Tool):
    name = "ide_open_file"
    category = Category.META
    description = (
        "Open a file in the person's editor, optionally at a line, to show them something."
    )
    input_schema = {
        "type": "object",
        "properties": {"path": {"type": "string"}, "line": {"type": "integer"}},
        "required": ["path"],
    }

    def match_target(self, args: dict[str, Any]) -> str:
        return str(args.get("path", ""))

    def paths(self, args: dict[str, Any]) -> list[str]:
        return [str(args["path"])] if args.get("path") else []

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
        path = str(ctx.resolve(str(args["path"])))
        await _ask(ctx, "ide/openFile", {"path": path, "line": args.get("line")})
        return ToolOutput(f"opened {path}")


DEBUG_ACTIONS = [
    "configurations", "start", "stop", "breakpoints", "set_breakpoint", "remove_breakpoint",
    "continue", "step_over", "step_into", "step_out", "pause", "wait", "stack", "variables",
    "evaluate",
]  # fmt: skip


class IdeDebug(Tool):
    name = "ide_debug"
    category = Category.EXEC  # starting a session runs the program
    description = (
        "Use the editor's debugger. Actions: configurations; start(name of a launch "
        "configuration, or program path); stop; breakpoints; set_breakpoint(path, line, "
        "condition?); remove_breakpoint(path, line); continue / step_over / step_into / "
        "step_out / pause; wait(seconds) until the program stops; stack; variables(frame?); "
        "evaluate(expression, frame?). Set breakpoints before start, then wait, then read "
        "stack and variables."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": DEBUG_ACTIONS},
            "name": {"type": "string"},
            "program": {"type": "string"},
            "path": {"type": "string"},
            "line": {"type": "integer"},
            "condition": {"type": "string"},
            "expression": {"type": "string"},
            "frame": {"type": "integer"},
            "seconds": {"type": "number"},
        },
        "required": ["action"],
    }

    def match_target(self, args: dict[str, Any]) -> str:
        detail = args.get("program") or args.get("name") or args.get("expression") or ""
        return f"{args.get('action', '')} {detail}".strip()

    def paths(self, args: dict[str, Any]) -> list[str]:
        return [str(args[k]) for k in ("path", "program") if args.get(k)]

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
        params = dict(args)
        for key in ("path", "program"):
            if params.get(key):
                params[key] = str(ctx.resolve(str(params[key])))
        ide = ctx.services.get("ide")
        if ide is None:
            raise ToolError("no editor is connected to this session")
        try:
            timeout = 20.0 + float(params.get("seconds") or 0)
            result = await ide.request("ide/debug", params, timeout=timeout)
        except TimeoutError:
            raise ToolError("the editor's debugger did not answer") from None
        except RuntimeError as exc:
            raise ToolError(str(exc)) from None
        return ToolOutput(
            result if isinstance(result, str) else json.dumps(result, indent=2, default=str)
        )


def ide_tools() -> list[Tool]:
    return [IdeDiagnostics(), IdeSelection(), IdeOpenFile(), IdeDebug()]
