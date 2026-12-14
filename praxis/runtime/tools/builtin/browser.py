"""Browser automation via Playwright (optional dependency, off by default).

Enable with `[tools.browser] enabled = true` and
`pip install playwright && playwright install chromium`.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlparse

from praxis.runtime.kernel.types import ToolOutput
from praxis.runtime.tools.base import Category, Tool, ToolContext, register_tool


async def _page(ctx: ToolContext):
    state = ctx.services.get("browser")
    if state is None:
        try:
            from playwright.async_api import async_playwright
        except ImportError:
            raise RuntimeError(
                "playwright is not installed: pip install playwright && playwright install chromium"
            ) from None
        pw = await async_playwright().start()
        cfg = ctx.settings.tools.browser
        browser = await pw.chromium.launch(headless=cfg.headless)
        # An approved session (cookies + local storage) saved earlier with save_session.
        stored = ctx.resolve(cfg.storage_state) if cfg.storage_state else None
        context = await browser.new_context(
            storage_state=str(stored) if stored and stored.is_file() else None
        )
        page = await context.new_page()
        page.set_default_timeout(ctx.settings.tools.browser.timeout_seconds * 1000)
        state = ctx.services["browser"] = {
            "pw": pw,
            "browser": browser,
            "context": context,
            "page": page,
        }
    return state["page"]


async def close_browser(services: dict[str, Any]) -> None:
    state = services.pop("browser", None)
    if state:
        await state["browser"].close()
        await state["pw"].stop()


@register_tool
class Browser(Tool):
    name = "browser"
    category = Category.NETWORK
    description = (
        "Drive a real browser. Actions: goto(url), text(), click(selector), "
        "fill(selector, value), screenshot(path), save_session(path), close(). "
        "save_session stores the logged-in state so later runs reuse an approved session."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "action": {"type": "string"},
            "url": {"type": "string"},
            "selector": {"type": "string"},
            "value": {"type": "string"},
            "path": {"type": "string"},
        },
        "required": ["action"],
    }

    def match_target(self, args: dict[str, Any]) -> str:
        return urlparse(str(args.get("url", ""))).netloc

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
        action = args["action"]
        cfg = ctx.settings.tools.browser
        try:
            if action == "close":
                await close_browser(ctx.services)
                return ToolOutput("browser closed")
            page = await _page(ctx)
            if action == "goto":
                host = urlparse(args["url"]).hostname or ""
                if cfg.allowed_hosts and host not in cfg.allowed_hosts:
                    return ToolOutput(
                        f"host '{host}' is not in tools.browser.allowed_hosts", is_error=True
                    )
                response = await page.goto(args["url"])
                return ToolOutput(
                    f"{page.url} -> HTTP {response.status if response else '?'}; "
                    f"title: {await page.title()}"
                )
            if action == "text":
                text = await page.inner_text("body")
                return ToolOutput(text[: ctx.settings.tools.read_max_chars])
            if action == "click":
                await page.click(args["selector"])
                return ToolOutput(f"clicked {args['selector']}")
            if action == "fill":
                await page.fill(args["selector"], args.get("value", ""))
                return ToolOutput(f"filled {args['selector']}")
            if action == "save_session":
                raw = args.get("path") or cfg.storage_state
                if not raw:
                    return ToolOutput(
                        "give a path or set tools.browser.storage_state", is_error=True
                    )
                target = ctx.resolve(raw)
                target.parent.mkdir(parents=True, exist_ok=True)
                await ctx.services["browser"]["context"].storage_state(path=str(target))
                return ToolOutput(
                    f"session saved to {target} (it contains login cookies: keep it private)"
                )
            if action == "screenshot":
                target = ctx.resolve(args.get("path") or str(ctx.scratch_dir / "screenshot.png"))
                await page.screenshot(path=str(target))
                return ToolOutput(f"saved {target}", metadata={"path": str(target)})
            return ToolOutput(f"unknown action '{action}'", is_error=True)
        except Exception as exc:  # noqa: BLE001 - browser errors go back to the model
            return ToolOutput(f"browser error: {exc}", is_error=True)
