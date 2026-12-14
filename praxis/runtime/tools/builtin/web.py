"""web_fetch and web_search: read a page, or search the web, from inside a session.

Both are NETWORK tools, so they ask before running in the default mode and are
blocked in plan and read-only modes like every other network call.
"""

from __future__ import annotations

import os
import re
from html import unescape
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlparse

import httpx

from praxis.runtime.kernel.types import ToolOutput
from praxis.runtime.tools.base import Category, Tool, ToolContext, register_tool

FETCH_TIMEOUT_SECONDS = 20.0
FETCH_MAX_BYTES = 3_000_000
DEFAULT_MAX_CHARS = 20_000
_USER_AGENT = "praxis-code/1.0 (+web_fetch)"


def _page_text(html: str, url: str) -> str:
    """The readable text of a page: trafilatura when installed, else stripped tags."""
    try:
        import trafilatura

        text = trafilatura.extract(
            html, url=url, include_links=True, include_tables=True, output_format="markdown"
        )
        if text:
            return text
    except Exception:  # noqa: BLE001 - extraction is best effort; fall back to tag stripping
        pass
    html = re.sub(r"(?is)<(script|style|noscript|svg)[^>]*>.*?</\1>", " ", html)
    text = re.sub(r"(?s)<[^>]+>", " ", html)
    return re.sub(r"[ \t\r\f\v]+", " ", re.sub(r"\n\s*\n+", "\n\n", unescape(text))).strip()


@register_tool
class WebFetch(Tool):
    name = "web_fetch"
    category = Category.NETWORK
    description = (
        "Fetch a web page (http or https) and return its readable text as markdown. "
        "Use it to read documentation, articles or an API reference the user points to."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "url": {"type": "string", "description": "the full http(s) URL"},
            "max_chars": {"type": "integer", "description": "cut the text at this length"},
        },
        "required": ["url"],
    }

    def match_target(self, args: dict[str, Any]) -> str:
        return str(args.get("url", ""))

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
        url = str(args["url"]).strip()
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            return ToolOutput("only absolute http(s) URLs can be fetched", is_error=True)
        limit = max(500, min(int(args.get("max_chars") or DEFAULT_MAX_CHARS), 100_000))
        try:
            async with (
                httpx.AsyncClient(
                    follow_redirects=True,
                    timeout=FETCH_TIMEOUT_SECONDS,
                    headers={"User-Agent": _USER_AGENT},
                ) as client,
                client.stream("GET", url) as response,
            ):
                chunks, size = [], 0
                async for chunk in response.aiter_bytes():
                    chunks.append(chunk)
                    size += len(chunk)
                    if size > FETCH_MAX_BYTES:
                        break
                body = b"".join(chunks)
                status = response.status_code
                final_url = str(response.url)
                ctype = response.headers.get("content-type", "")
                encoding = response.encoding or "utf-8"
        except httpx.HTTPError as exc:
            return ToolOutput(f"could not fetch {url}: {exc}", is_error=True)
        raw = body.decode(encoding, errors="replace")
        if status >= 400:
            return ToolOutput(f"{final_url} answered HTTP {status}", is_error=True)
        text = (
            _page_text(raw, final_url) if "html" in ctype or "<html" in raw[:500].lower() else raw
        )
        truncated = len(text) > limit
        text = text[:limit]
        header = f"# {final_url}\n(HTTP {status}, {ctype or 'unknown type'})\n\n"
        return ToolOutput(
            header + text + ("\n\n[truncated]" if truncated else ""),
            metadata={
                "url": final_url,
                "status": status,
                "chars": len(text),
                "truncated": truncated,
            },
        )


@register_tool
class WebSearch(Tool):
    name = "web_search"
    category = Category.NETWORK
    description = (
        "Search the web and return titles, URLs and snippets. Set news=true for recent news. "
        "Follow up with web_fetch to read a result in full."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "query": {"type": "string"},
            "max_results": {"type": "integer", "description": "1 to 10, default 5"},
            "news": {"type": "boolean", "description": "search recent news"},
        },
        "required": ["query"],
    }

    def match_target(self, args: dict[str, Any]) -> str:
        return str(args.get("query", ""))

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
        try:
            from praxis.connectors.web.search_provider import (
                SearchProviderError,
                build_search_provider,
            )
        except ImportError:
            return ToolOutput("web search needs the praxis platform package", is_error=True)
        settings = SimpleNamespace(
            web_search_provider=os.environ.get("PRAXIS_WEB_SEARCH_PROVIDER", "auto"),
            tavily_api_key=os.environ.get("PRAXIS_TAVILY_API_KEY") or None,
        )
        count = max(1, min(int(args.get("max_results") or 5), 10))
        try:
            provider = build_search_provider(settings)
            results = await provider.search(
                str(args["query"]), count, news=bool(args.get("news", False))
            )
        except SearchProviderError as exc:
            return ToolOutput(f"web search failed: {exc}", is_error=True)
        if not results:
            return ToolOutput("no results")
        lines = [
            f"{i}. {r.title}\n   {r.url}\n   {r.content[:400]}" for i, r in enumerate(results, 1)
        ]
        return ToolOutput(
            "\n\n".join(lines),
            metadata={
                "results": [{"title": r.title, "url": r.url, "content": r.content} for r in results]
            },
        )
