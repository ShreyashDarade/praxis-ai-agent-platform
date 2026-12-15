"""Computer use on this machine, and an Android bridge over adb.

computer: screenshots (scaled, so the model sees a manageable image) and mouse and keyboard
actions in the screenshot's own coordinates; Praxis maps them back to the real screen. Also
window listing and focus (pywinauto) and the clipboard. Off by default (`[tools.computer]
enabled = true`); every call is EXEC, so it asks unless a rule allows it.

android: devices, shell, screenshot, tap, swipe, text, key and install, through adb. Off by
default (`[tools.android] enabled = true`); says plainly when adb is not installed.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import io
import shutil
import subprocess
import sys
from typing import Any

from praxis.runtime.kernel.errors import ToolError
from praxis.runtime.kernel.types import ToolOutput
from praxis.runtime.tools.base import Category, Tool, ToolContext, register_tool

_DPI_SET = False


def _dpi_aware() -> None:
    """Physical pixels everywhere, so screenshot and mouse coordinates agree on scaled displays."""
    global _DPI_SET
    if _DPI_SET or sys.platform != "win32":
        return
    import ctypes

    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except (AttributeError, OSError):
        with contextlib.suppress(AttributeError, OSError):
            ctypes.windll.user32.SetProcessDPIAware()
    _DPI_SET = True


def _image_output(img, label: str, max_side: int) -> tuple[ToolOutput, float]:
    width, height = img.size
    scale = min(1.0, max_side / max(width, height))
    if scale < 1.0:
        img = img.resize((round(width * scale), round(height * scale)))
    buf = io.BytesIO()
    img.convert("RGB").save(buf, "PNG", optimize=True)
    text = (
        f"[{label}: screen {width}x{height}, image {img.size[0]}x{img.size[1]}; "
        "give coordinates in the image's pixels]"
    )
    images = [{"media_type": "image/png", "data": base64.b64encode(buf.getvalue()).decode()}]
    return ToolOutput(text, metadata={"images": images}), scale


@register_tool
class Computer(Tool):
    name = "computer"
    category = Category.EXEC
    description = (
        "Use this computer's screen, mouse and keyboard. Take a screenshot first; give x/y in "
        "that screenshot's pixels. Actions: screenshot, click(x,y,button?,double?), "
        "move(x,y), drag(x,y,to_x,to_y), scroll(x,y,amount: + up, - down), type(text), "
        "key(keys, e.g. 'ctrl+s' or 'enter'), cursor, windows, focus(title), "
        "clipboard_get, clipboard_set(text). Take another screenshot to check the result."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": [
                    "screenshot",
                    "click",
                    "move",
                    "drag",
                    "scroll",
                    "type",
                    "key",
                    "cursor",
                    "windows",
                    "focus",
                    "clipboard_get",
                    "clipboard_set",
                ],
            },
            "x": {"type": "integer"},
            "y": {"type": "integer"},
            "to_x": {"type": "integer"},
            "to_y": {"type": "integer"},
            "button": {"type": "string", "enum": ["left", "right", "middle"]},
            "double": {"type": "boolean"},
            "amount": {"type": "integer"},
            "text": {"type": "string"},
            "keys": {"type": "string"},
            "title": {"type": "string"},
        },
        "required": ["action"],
    }

    def match_target(self, args: dict[str, Any]) -> str:
        action = str(args.get("action", ""))
        detail = args.get("text") or args.get("keys") or args.get("title") or ""
        return f"{action} {detail}".strip()[:200]

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
        return await asyncio.to_thread(self._run, args, ctx)

    def _run(self, args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
        try:
            import pyautogui
        except ImportError:
            raise ToolError("computer use needs pyautogui: pip install pyautogui") from None
        _dpi_aware()
        pyautogui.FAILSAFE = True  # slam the mouse into a corner to stop
        pyautogui.PAUSE = 0.05
        cfg = ctx.settings.tools.computer
        state = ctx.services.setdefault("computer", {"scale": 1.0})
        action = args["action"]

        def point(xk: str = "x", yk: str = "y") -> tuple[int, int]:
            if args.get(xk) is None or args.get(yk) is None:
                raise ToolError(f"{action} needs {xk} and {yk} (screenshot pixels)")
            scale = state["scale"] or 1.0
            sw, sh = pyautogui.size()
            px, py = round(int(args[xk]) / scale), round(int(args[yk]) / scale)
            if not (0 <= px < sw and 0 <= py < sh):
                raise ToolError(f"({args[xk]}, {args[yk]}) is off the screen")
            return px, py

        if action == "screenshot":
            output, state["scale"] = _image_output(
                pyautogui.screenshot(), "screenshot", cfg.max_side
            )
            return output
        if action in ("type", "key", "click", "drag", "scroll"):
            self._guard_foreground(cfg.blocked_titles)
        if action == "click":
            x, y = point()
            pyautogui.click(
                x, y, clicks=2 if args.get("double") else 1, button=args.get("button", "left")
            )
            return ToolOutput(f"clicked at {args['x']},{args['y']}")
        if action == "move":
            pyautogui.moveTo(*point(), duration=0.1)
            return ToolOutput("moved")
        if action == "drag":
            x, y = point()
            tx, ty = point("to_x", "to_y")
            pyautogui.moveTo(x, y)
            pyautogui.dragTo(tx, ty, duration=0.3, button=args.get("button", "left"))
            return ToolOutput("dragged")
        if action == "scroll":
            if args.get("x") is not None:
                pyautogui.moveTo(*point())
            pyautogui.scroll(int(args.get("amount", -5)) * 100)
            return ToolOutput("scrolled")
        if action == "type":
            text = str(args.get("text", ""))
            if not text:
                raise ToolError("type needs text")
            pyautogui.write(text, interval=0.01) if text.isascii() else self._paste(text)
            return ToolOutput(f"typed {len(text)} characters")
        if action == "key":
            keys = [k.strip().lower() for k in str(args.get("keys", "")).split("+") if k.strip()]
            if not keys:
                raise ToolError("key needs keys, e.g. 'ctrl+s'")
            bad = [k for k in keys if k not in pyautogui.KEYBOARD_KEYS]
            if bad:
                raise ToolError(f"unknown key: {', '.join(bad)}")
            pyautogui.hotkey(*keys)
            return ToolOutput(f"pressed {'+'.join(keys)}")
        if action == "cursor":
            x, y = pyautogui.position()
            scale = state["scale"] or 1.0
            return ToolOutput(
                f"cursor at {round(x * scale)},{round(y * scale)} (screenshot pixels)"
            )
        if action == "windows":
            return ToolOutput("\n".join(self._windows()) or "no visible windows")
        if action == "focus":
            title = str(args.get("title", ""))
            if any(b.lower() in title.lower() for b in cfg.blocked_titles):
                raise ToolError(f"'{title}' is a protected window")
            return ToolOutput(self._focus(title))
        if action == "clipboard_get":
            import pyperclip

            return ToolOutput(pyperclip.paste()[:20_000] or "(clipboard is empty)")
        if action == "clipboard_set":
            import pyperclip

            pyperclip.copy(str(args.get("text", "")))
            return ToolOutput("clipboard set")
        raise ToolError(f"unknown action {action!r}")

    @staticmethod
    def _paste(text: str) -> None:
        import pyautogui
        import pyperclip

        before = pyperclip.paste()
        pyperclip.copy(text)
        pyautogui.hotkey("ctrl", "v")
        pyperclip.copy(before)

    @staticmethod
    def _foreground_title() -> str:
        if sys.platform != "win32":
            return ""
        import ctypes

        user32 = ctypes.windll.user32
        hwnd = user32.GetForegroundWindow()
        buf = ctypes.create_unicode_buffer(512)
        user32.GetWindowTextW(hwnd, buf, 512)
        return buf.value

    def _guard_foreground(self, blocked: list[str]) -> None:
        title = self._foreground_title()
        if any(b.lower() in title.lower() for b in blocked):
            raise ToolError(f"the active window '{title}' is protected; computer use stops here")

    @staticmethod
    def _windows() -> list[str]:
        from pywinauto import Desktop

        out = []
        for w in Desktop(backend="uia").windows():
            try:
                title = w.window_text()
                if title and w.is_visible():
                    r = w.rectangle()
                    out.append(f"{title}  [{r.left},{r.top} {r.width()}x{r.height()}]")
            except Exception:  # windows come and go while listing
                continue
        return out

    @staticmethod
    def _focus(title: str) -> str:
        from pywinauto import Desktop

        for w in Desktop(backend="uia").windows():
            try:
                if title.lower() in w.window_text().lower():
                    w.set_focus()
                    return f"focused {w.window_text()}"
            except Exception:
                continue
        raise ToolError(f"no window titled like '{title}'")


def _adb(ctx: ToolContext) -> str:
    cfg = ctx.settings.tools.android
    found = cfg.adb_path or shutil.which("adb")
    if not found:
        raise ToolError(
            "adb is not installed. Install Android SDK platform-tools, put adb on PATH (or set "
            "[tools.android] adb_path), turn on USB debugging on the phone and connect it."
        )
    return found


@register_tool
class Android(Tool):
    name = "android"
    category = Category.EXEC
    description = (
        "Drive an Android device over adb. Actions: devices, shell(command), screenshot, "
        "tap(x,y), swipe(x,y,to_x,to_y), text(text), key(keycode, e.g. KEYCODE_HOME), "
        "install(path). Pass serial when more than one device is connected."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": [
                    "devices",
                    "shell",
                    "screenshot",
                    "tap",
                    "swipe",
                    "text",
                    "key",
                    "install",
                ],
            },
            "serial": {"type": "string"},
            "command": {"type": "string"},
            "x": {"type": "integer"},
            "y": {"type": "integer"},
            "to_x": {"type": "integer"},
            "to_y": {"type": "integer"},
            "text": {"type": "string"},
            "keycode": {"type": "string"},
            "path": {"type": "string"},
        },
        "required": ["action"],
    }

    def match_target(self, args: dict[str, Any]) -> str:
        return f"{args.get('action', '')} {args.get('command') or args.get('path') or ''}".strip()

    def paths(self, args: dict[str, Any]) -> list[str]:
        return [args["path"]] if args.get("action") == "install" and args.get("path") else []

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
        adb = _adb(ctx)
        base = [adb] + (["-s", args["serial"]] if args.get("serial") else [])
        action = args["action"]

        def call(*argv: str, binary: bool = False) -> bytes | str:
            proc = subprocess.run(base + list(argv), capture_output=True, timeout=120)
            if proc.returncode != 0:
                raise ToolError(
                    proc.stderr.decode(errors="replace").strip() or f"adb exit {proc.returncode}"
                )
            return proc.stdout if binary else proc.stdout.decode(errors="replace")

        def need(*keys: str) -> list[str]:
            missing = [k for k in keys if args.get(k) is None]
            if missing:
                raise ToolError(f"{action} needs {', '.join(missing)}")
            return [str(args[k]) for k in keys]

        if action == "devices":
            return ToolOutput(await asyncio.to_thread(call, "devices", "-l"))
        if action == "shell":
            return ToolOutput((await asyncio.to_thread(call, "shell", *need("command")))[-20_000:])
        if action == "screenshot":
            from PIL import Image

            raw = await asyncio.to_thread(call, "exec-out", "screencap", "-p", binary=True)
            output, _ = _image_output(Image.open(io.BytesIO(raw)), "android screenshot", 1280)
            output.text += " (tap uses the device's own pixels: scale up by screen/image)"
            return output
        if action == "tap":
            await asyncio.to_thread(call, "shell", "input", "tap", *need("x", "y"))
            return ToolOutput("tapped")
        if action == "swipe":
            await asyncio.to_thread(
                call, "shell", "input", "swipe", *need("x", "y", "to_x", "to_y"), "300"
            )
            return ToolOutput("swiped")
        if action == "text":
            (text,) = need("text")
            await asyncio.to_thread(call, "shell", "input", "text", text.replace(" ", "%s"))
            return ToolOutput("typed")
        if action == "key":
            await asyncio.to_thread(call, "shell", "input", "keyevent", *need("keycode"))
            return ToolOutput("key sent")
        if action == "install":
            (path,) = need("path")
            return ToolOutput(
                await asyncio.to_thread(call, "install", "-r", str(ctx.resolve(path)))
            )
        raise ToolError(f"unknown action {action!r}")
