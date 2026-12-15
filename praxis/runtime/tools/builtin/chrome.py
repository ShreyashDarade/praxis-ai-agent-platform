# ruff: noqa: E501
"""Browser tools that act in the person's own Chrome or Edge, through the Praxis extension.

The agent works only inside a "Praxis" tab group the extension keeps, so it never sees the
person's other tabs. Off by default (`[tools.chrome] enabled = true`, or Settings > Connect
browser). Each tool is one call over the bridge (praxis.runtime.browser.bridge).
"""

from __future__ import annotations

import base64
import io
import mimetypes
import os
from typing import Any
from urllib.parse import urlparse

from praxis.runtime.kernel.errors import ToolError
from praxis.runtime.kernel.types import ToolOutput
from praxis.runtime.tools.base import Category, Tool, ToolContext, register_tool

TAB = {
    "tab_id": {
        "type": "integer",
        "description": "a tab from chrome_tabs_context; default: the active Praxis tab",
    }
}

SPECS: list[dict[str, Any]] = [
    {"name": "tabs_context", "category": Category.READ,
     "description": "List the tabs in the Praxis tab group (the only tabs you may use), with ids, titles and addresses.",
     "props": {}},
    {"name": "tabs_create", "category": Category.NETWORK,
     "description": "Open a new tab in the Praxis tab group, optionally at an address.",
     "props": {"url": {"type": "string"}}},
    {"name": "tabs_close", "category": Category.NETWORK, "description": "Close a tab in the Praxis tab group.",
     "props": {**TAB}, "required": ["tab_id"]},
    {"name": "navigate", "category": Category.NETWORK,
     "description": "Go to an address in a Praxis tab, or 'back' / 'forward'. Waits for the page to load.",
     "props": {"url": {"type": "string"}, **TAB}, "required": ["url"]},
    {"name": "read_page", "category": Category.READ,
     "description": "An outline of the page (roles, names, states) where every element has a ref like ref_12 "
                    "that other tools accept. filter 'interactive' lists only controls; ref_id reads one part.",
     "props": {"filter": {"type": "string", "enum": ["all", "interactive"]}, "ref_id": {"type": "string"},
               "depth": {"type": "integer"}, **TAB}},
    {"name": "find", "category": Category.READ,
     "description": "Find elements by words (label, text, placeholder, role), with refs and positions.",
     "props": {"query": {"type": "string"}, **TAB}, "required": ["query"]},
    {"name": "get_page_text", "category": Category.READ,
     "description": "The readable text of the page (its main content), for reading articles and results.",
     "props": {**TAB}},
    {"name": "form_input", "category": Category.NETWORK,
     "description": "Set a form field by ref: text inputs, text areas, selects (by option text or value), checkboxes.",
     "props": {"ref": {"type": "string"}, "value": {}, **TAB}, "required": ["ref", "value"]},
    {"name": "computer", "category": Category.NETWORK, "timeout_extra": 15,
     "description": "See and use the page like a person. Actions: screenshot, zoom(region [x0,y0,x1,y1]), "
                    "left_click / right_click / double_click / triple_click / hover (coordinate [x,y] in "
                    "screenshot pixels, or ref), left_click_drag(coordinate, to_coordinate), "
                    "scroll(coordinate, scroll_direction, scroll_amount), scroll_to(ref), type(text), "
                    "key(text: 'Enter', 'ctrl+a', several separated by spaces; repeat), wait(duration seconds).",
     "props": {"action": {"type": "string", "enum": ["screenshot", "zoom", "left_click", "right_click", "double_click",
                                                     "triple_click", "hover", "left_click_drag", "scroll", "scroll_to",
                                                     "type", "key", "wait"]},
               "coordinate": {"type": "array", "items": {"type": "number"}},
               "to_coordinate": {"type": "array", "items": {"type": "number"}},
               "region": {"type": "array", "items": {"type": "number"}},
               "ref": {"type": "string"}, "text": {"type": "string"},
               "scroll_direction": {"type": "string", "enum": ["up", "down", "left", "right"]},
               "scroll_amount": {"type": "integer"}, "duration": {"type": "number"}, "repeat": {"type": "integer"},
               **TAB},
     "required": ["action"]},
    {"name": "javascript", "category": Category.EXEC,
     "description": "Run JavaScript in the page (as an async function body; use return to get a value back).",
     "props": {"code": {"type": "string"}, **TAB}, "required": ["code"]},
    {"name": "read_console_messages", "category": Category.READ,
     "description": "Console messages and uncaught errors from a Praxis tab. pattern filters by regex.",
     "props": {"pattern": {"type": "string"}, "only_errors": {"type": "boolean"}, "clear": {"type": "boolean"},
               "limit": {"type": "integer"}, **TAB}},
    {"name": "read_network_requests", "category": Category.READ,
     "description": "Network requests from a Praxis tab: method, status and address. url_pattern filters.",
     "props": {"url_pattern": {"type": "string"}, "clear": {"type": "boolean"}, "limit": {"type": "integer"}, **TAB}},
    {"name": "resize_window", "category": Category.NETWORK, "description": "Resize the browser window.",
     "props": {"width": {"type": "integer"}, "height": {"type": "integer"}, **TAB}, "required": ["width", "height"]},
    {"name": "file_upload", "category": Category.NETWORK,
     "description": "Attach files from the workspace to a file input, by ref.",
     "props": {"ref": {"type": "string"}, "paths": {"type": "array", "items": {"type": "string"}}, **TAB},
     "required": ["ref", "paths"]},
    {"name": "upload_image", "category": Category.NETWORK,
     "description": "Give an image file from the workspace to a page element by ref (a file input or a drop zone).",
     "props": {"ref": {"type": "string"}, "path": {"type": "string"}, **TAB}, "required": ["ref", "path"]},
    {"name": "gif", "tool": "gif", "category": Category.NETWORK,
     "description": "Record what you do in the browser as an animated GIF: start, stop, export(path), clear. "
                    "Each action while recording adds a frame, with clicks marked.",
     "props": {"action": {"type": "string", "enum": ["start", "stop", "export", "clear"]}, "path": {"type": "string"}},
     "required": ["action"]},
    {"name": "shortcuts_list", "category": Category.READ,
     "description": "Workflows the person taught in the Praxis side panel.", "props": {}},
    {"name": "shortcuts_execute", "category": Category.NETWORK,
     "description": "Start a taught workflow by name: opens its start page and returns its steps to follow.",
     "props": {"name": {"type": "string"}}, "required": ["name"]},
    {"name": "batch", "category": Category.NETWORK,
     "description": "Run several browser tool calls in order in one step (up to 20), stopping at the first failure. "
                    "Each action: {tool: 'navigate' | 'computer' | 'form_input' | ..., args: {...}}.",
     "props": {"actions": {"type": "array", "items": {"type": "object"}}}, "required": ["actions"]},
    {"name": "switch_browser", "tool": None, "category": Category.META,
     "description": "List connected browsers (Chrome, Edge, ...), or switch to one by id.",
     "props": {"browser_id": {"type": "string"}}},
]  # fmt: skip


def _bridge(ctx: ToolContext):
    from praxis.runtime.browser.bridge import BrowserBridge

    if not ctx.settings.home:
        raise ToolError("this session has no home folder for the browser bridge")
    return BrowserBridge.for_home(ctx.settings.home)


def _check_url(ctx: ToolContext, url: str) -> None:
    host = (urlparse(url if "://" in url else f"https://{url}").hostname or "").lower()
    for blocked in ctx.settings.tools.chrome.blocked_hosts:
        b = blocked.lower().lstrip("*.")
        if host == b or host.endswith("." + b):
            raise ToolError(f"{host} is blocked by tools.chrome.blocked_hosts")


def assemble_gif(frames: list[dict[str, Any]], path) -> int:
    from PIL import Image, ImageDraw

    images = []
    for f in frames:
        img = Image.open(io.BytesIO(base64.b64decode(f["data"]))).convert("RGB")
        action = f.get("action") or {}
        vp = f.get("viewport") or {}
        if "x" in action and vp.get("w"):
            s = img.width / vp["w"]
            x, y = action["x"] * s, action["y"] * s
            draw = ImageDraw.Draw(img)
            for r, w in ((16, 4), (26, 2)):
                draw.ellipse((x - r, y - r, x + r, y + r), outline=(65, 199, 176), width=w)
        images.append(img.quantize(colors=200))
    if not images:
        raise ToolError("no frames recorded: start recording, act in the browser, then export")
    images[0].save(
        path, save_all=True, append_images=images[1:], duration=800, loop=0, optimize=True
    )
    return len(images)


class _ChromeTool(Tool):
    spec_: dict[str, Any]

    def match_target(self, args: dict[str, Any]) -> str:
        return str(
            args.get("url") or args.get("action") or args.get("query") or args.get("ref")
            or args.get("name") or args.get("path") or ""
        )[:200]  # fmt: skip

    def paths(self, args: dict[str, Any]) -> list[str]:
        out = [str(p) for p in args.get("paths") or []]
        if args.get("path"):
            out.append(str(args["path"]))
        return out

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
        spec = self.spec_
        bridge = _bridge(ctx)
        cfg = ctx.settings.tools.chrome
        if spec["name"] == "switch_browser":
            if args.get("browser_id"):
                try:
                    bridge.switch(str(args["browser_id"]))
                except KeyError:
                    raise ToolError(f"no connected browser {args['browser_id']!r}") from None
            st = bridge.status()
            rows = [
                f"{'*' if b['active'] else ' '} {b['id']}  {b['browser']} {b['version']}"
                for b in st["browsers"]
            ]
            return ToolOutput("\n".join(rows) or "no browser is connected")
        tool = spec.get("tool") or spec["name"]
        args = dict(args)
        if spec["name"] in ("navigate", "tabs_create") and args.get("url") not in (
            None,
            "back",
            "forward",
        ):
            _check_url(ctx, str(args["url"]))
        if spec["name"] == "file_upload":
            args["paths"] = [str(ctx.resolve(p)) for p in args.get("paths") or []]
            missing = [p for p in args["paths"] if not os.path.isfile(p)]
            if missing:
                raise ToolError(f"not found: {', '.join(missing)}")
        if spec["name"] == "upload_image":
            path = ctx.resolve(str(args.pop("path")))
            if not path.is_file():
                raise ToolError(f"{path} does not exist")
            args.update(
                data=base64.b64encode(path.read_bytes()).decode(),
                media_type=mimetypes.guess_type(path.name)[0] or "image/png",
                filename=path.name,
            )
        export_to = None
        if spec["name"] == "gif" and args.get("action") == "export":
            if not args.get("path"):
                raise ToolError("export needs a path ending in .gif")
            export_to = ctx.resolve(str(args["path"]))
            args = {"action": "frames"}
        try:
            result = await bridge.call(
                tool, args, timeout=cfg.timeout_seconds + spec.get("timeout_extra", 0)
            )
        except (ConnectionError, TimeoutError, RuntimeError) as exc:
            raise ToolError(str(exc)) from None
        if export_to is not None:
            export_to.parent.mkdir(parents=True, exist_ok=True)
            n = assemble_gif(result.get("frames") or [], export_to)
            return ToolOutput(f"saved {export_to.name}: {n} frames")
        images = result.get("images") or []
        return ToolOutput(
            str(result.get("text", "")), metadata={"images": images} if images else {}
        )


for _spec in SPECS:
    _props = _spec["props"]
    _cls = type(
        f"Chrome_{_spec['name']}",
        (_ChromeTool,),
        {
            "name": f"chrome_{_spec['name']}",
            "category": _spec["category"],
            "description": _spec["description"],
            "input_schema": {
                "type": "object",
                "properties": _props,
                "required": _spec.get("required", []),
            },
            "spec_": _spec,
        },
    )
    register_tool(_cls)

