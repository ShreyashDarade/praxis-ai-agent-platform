"""MCP client: connect to configured Model Context Protocol servers and expose their tools.

Each server runs in its own task that holds the transport and ClientSession open
until shutdown (anyio contexts must be entered and exited in the same task). Its
tools join the session as `mcp__<server>__<tool>`; resources are reached through
the `mcp_list_resources` / `mcp_read_resource` built-in tools.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from praxis.runtime.config.schema import McpSection, McpServerConfig
from praxis.runtime.kernel.types import ToolOutput
from praxis.runtime.tools.base import Category, Tool, ToolContext

_SAFE = re.compile(r"[^A-Za-z0-9_-]+")


def tool_name(server: str, tool: str) -> str:
    return f"mcp__{_SAFE.sub('_', server)}__{_SAFE.sub('_', tool)}"[:64]


def project_servers(cwd: Path) -> dict[str, McpServerConfig]:
    """Servers from `.mcp.json` (Claude-style `mcpServers`) and `.praxis/mcp.json`."""
    found: dict[str, McpServerConfig] = {}
    for path in (cwd / ".mcp.json", cwd / ".praxis" / "mcp.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        servers = data.get("mcpServers", data.get("servers", {})) if isinstance(data, dict) else {}
        for name, raw in (servers or {}).items():
            if not isinstance(raw, dict):
                continue
            raw = dict(raw)
            if "type" not in raw:
                raw["type"] = "http" if raw.get("url") else "stdio"
            if raw["type"] == "streamable-http":
                raw["type"] = "http"
            try:
                found[name] = McpServerConfig.model_validate(
                    {k: v for k, v in raw.items() if k in McpServerConfig.model_fields}
                )
            except Exception:  # noqa: BLE001 - a broken entry is skipped, not fatal
                continue
    return found


def _expand(value: str) -> str:
    return os.path.expandvars(value)


@dataclass
class ServerState:
    name: str
    config: McpServerConfig
    status: str = "pending"  # pending | connected | failed | disabled | closed
    error: str | None = None
    tools: list[dict[str, Any]] = field(default_factory=list)
    resources: list[dict[str, Any]] = field(default_factory=list)
    instructions: str = ""
    session: Any = None
    task: asyncio.Task | None = None
    stop: asyncio.Event = field(default_factory=asyncio.Event)


class McpManager:
    def __init__(self, config: McpSection, cwd: Path, policy=None) -> None:
        self.config = config
        self.cwd = cwd
        servers = dict(config.servers)
        if config.project_files:
            for name, cfg in project_servers(cwd).items():
                servers.setdefault(name, cfg)
        if policy is not None:
            from fnmatch import fnmatch

            servers = {
                n: c
                for n, c in servers.items()
                if not any(fnmatch(n, p) for p in policy.denied_mcp_servers)
                and (
                    not policy.allowed_mcp_servers
                    or any(fnmatch(n, p) for p in policy.allowed_mcp_servers)
                )
            }
        self.servers: dict[str, ServerState] = {
            name: ServerState(name, cfg, status="pending" if cfg.enabled else "disabled")
            for name, cfg in servers.items()
        }

    # -- lifecycle ------------------------------------------------------- #

    async def start(self) -> None:
        pending = [s for s in self.servers.values() if s.status == "pending"]
        await asyncio.gather(*(self._connect(s) for s in pending), return_exceptions=True)

    async def _connect(self, state: ServerState) -> None:
        ready: asyncio.Future = asyncio.get_running_loop().create_future()
        state.stop = asyncio.Event()
        state.task = asyncio.create_task(self._hold(state, ready), name=f"mcp:{state.name}")
        try:
            await asyncio.wait_for(asyncio.shield(ready), self.config.connect_timeout_seconds)
        except TimeoutError:
            state.status, state.error = "failed", "timed out connecting"
            state.stop.set()
        except Exception as exc:  # noqa: BLE001
            state.status, state.error = "failed", str(exc)

    async def _hold(self, state: ServerState, ready: asyncio.Future) -> None:
        from mcp import ClientSession

        cfg = state.config
        try:
            async with contextlib.AsyncExitStack() as stack:
                if cfg.type == "stdio":
                    from mcp import StdioServerParameters
                    from mcp.client.stdio import stdio_client

                    if not cfg.command:
                        raise ValueError("stdio server needs a command")
                    params = StdioServerParameters(
                        command=_expand(cfg.command),
                        args=[_expand(a) for a in cfg.args],
                        env={**os.environ, **{k: _expand(v) for k, v in cfg.env.items()}},
                        cwd=str(self.cwd),
                    )
                    read, write = await stack.enter_async_context(stdio_client(params))
                elif cfg.type == "http":
                    from mcp.client.streamable_http import streamablehttp_client

                    read, write, _ = await stack.enter_async_context(
                        streamablehttp_client(
                            _expand(cfg.url or ""),
                            headers={k: _expand(v) for k, v in cfg.headers.items()},
                        )
                    )
                else:
                    from mcp.client.sse import sse_client

                    read, write = await stack.enter_async_context(
                        sse_client(
                            _expand(cfg.url or ""),
                            headers={k: _expand(v) for k, v in cfg.headers.items()},
                        )
                    )
                session = await stack.enter_async_context(ClientSession(read, write))
                init = await session.initialize()
                state.instructions = getattr(init, "instructions", "") or ""
                listed = await session.list_tools()
                state.tools = [
                    {
                        "name": t.name,
                        "description": t.description or "",
                        "input_schema": t.inputSchema or {"type": "object", "properties": {}},
                        "read_only": bool(getattr(t.annotations, "readOnlyHint", False))
                        if t.annotations
                        else False,
                    }
                    for t in listed.tools
                ]
                caps = getattr(init, "capabilities", None)
                if caps is not None and getattr(caps, "resources", None):
                    with contextlib.suppress(Exception):
                        res = await session.list_resources()
                        state.resources = [
                            {"uri": str(r.uri), "name": r.name, "mime_type": r.mimeType}
                            for r in res.resources
                        ]
                state.session = session
                state.status, state.error = "connected", None
                if not ready.done():
                    ready.set_result(True)
                await state.stop.wait()
        except Exception as exc:  # noqa: BLE001 - recorded on the state, shown by /mcp
            state.status, state.error = "failed", f"{type(exc).__name__}: {exc}"
            if not ready.done():
                ready.set_exception(exc)
        finally:
            state.session = None
            if state.status == "connected":
                state.status = "closed"

    async def close(self) -> None:
        for state in self.servers.values():
            state.stop.set()
        tasks = [s.task for s in self.servers.values() if s.task]
        if tasks:
            with contextlib.suppress(Exception):
                await asyncio.wait(tasks, timeout=5)

    async def reconnect(self, name: str) -> ServerState:
        state = self.servers[name]
        state.stop.set()
        if state.task:
            with contextlib.suppress(Exception):
                await asyncio.wait([state.task], timeout=5)
        state.status, state.error, state.tools = "pending", None, []
        await self._connect(state)
        return state

    # -- calls --------------------------------------------------------- #

    def tools(self) -> list[Tool]:
        out: list[Tool] = []
        for state in self.servers.values():
            if state.status != "connected":
                continue
            for spec in state.tools:
                out.append(McpTool(self, state.name, spec))
        return out

    def _session(self, server: str):
        state = self.servers.get(server)
        if state is None:
            raise KeyError(f"no MCP server '{server}'")
        if state.status != "connected" or state.session is None:
            raise RuntimeError(f"MCP server '{server}' is {state.status}: {state.error or ''}")
        return state.session

    async def call(self, server: str, tool: str, args: dict[str, Any]) -> ToolOutput:
        session = self._session(server)
        result = await asyncio.wait_for(
            session.call_tool(tool, args), timeout=self.config.call_timeout_seconds
        )
        return self._render(
            result.content,
            bool(getattr(result, "isError", False)),
            getattr(result, "structuredContent", None),
        )

    async def read_resource(self, server: str, uri: str) -> ToolOutput:
        from pydantic import AnyUrl

        session = self._session(server)
        result = await asyncio.wait_for(
            session.read_resource(AnyUrl(uri)), timeout=self.config.call_timeout_seconds
        )
        parts = []
        for item in result.contents:
            text = getattr(item, "text", None)
            parts.append(text if text is not None else f"[binary {getattr(item, 'mimeType', '')}]")
        return ToolOutput(self._clip("\n".join(parts)), metadata={"uri": uri})

    def _clip(self, text: str) -> str:
        limit = self.config.max_output_chars
        return text if len(text) <= limit else text[:limit] + "\n[truncated]"

    def _render(self, content: list, is_error: bool, structured: Any) -> ToolOutput:
        parts: list[str] = []
        images: list[dict[str, str]] = []
        for item in content or []:
            kind = getattr(item, "type", "")
            if kind == "text":
                parts.append(item.text)
            elif kind == "image":
                images.append({"media_type": item.mimeType, "data": item.data})
                parts.append(f"[image {item.mimeType}]")
            elif kind == "resource":
                res = item.resource
                parts.append(getattr(res, "text", None) or f"[resource {res.uri}]")
            else:
                parts.append(str(item))
        if structured and not parts:
            parts.append(json.dumps(structured, indent=2, default=str))
        meta: dict[str, Any] = {}
        if images:
            meta["images"] = images
        if structured:
            meta["structured"] = structured
        return ToolOutput(
            self._clip("\n".join(parts) or "(no output)"), is_error=is_error, metadata=meta
        )

    def status(self) -> list[dict[str, Any]]:
        return [
            {
                "name": s.name,
                "type": s.config.type,
                "status": s.status,
                "error": s.error,
                "tools": [t["name"] for t in s.tools],
                "resources": len(s.resources),
                "trust": s.config.trust,
                "target": s.config.url
                or " ".join([s.config.command or "", *s.config.args]).strip(),
            }
            for s in self.servers.values()
        ]


class McpTool(Tool):
    """One tool of one MCP server, as a session tool."""

    def __init__(self, manager: McpManager, server: str, spec: dict[str, Any]) -> None:
        self.manager = manager
        self.server = server
        self.remote = spec["name"]
        self.name = tool_name(server, spec["name"])
        self.description = f"[MCP {server}] {spec['description']}".strip()[:1024]
        schema = spec.get("input_schema") or {}
        self.input_schema = (
            schema if schema.get("type") == "object" else {"type": "object", "properties": {}}
        )
        trusted = spec.get("read_only") or manager.servers[server].config.trust == "read"
        self.category = Category.READ if trusted else Category.EXEC

    def match_target(self, args: dict[str, Any]) -> str:
        return f"{self.server}/{self.remote}"

    def describe(self, args: dict[str, Any]) -> str:
        brief = json.dumps(args, default=str)
        return f"{self.server}.{self.remote}({brief[:160]})"

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
        try:
            return await self.manager.call(self.server, self.remote, args)
        except TimeoutError:
            return ToolOutput(f"MCP call timed out ({self.server}.{self.remote})", is_error=True)
        except Exception as exc:  # noqa: BLE001
            return ToolOutput(f"MCP call failed: {exc}", is_error=True)
