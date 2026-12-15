"""`praxis code mcp serve`: expose this runtime's tools to any MCP client.

Every call goes through the agent's own pipeline (`Agent.invoke_tool`): argument
checks, hooks, permission rules and checkpoints. Nobody can answer a prompt over
MCP, so an `ask` decision fails fast unless the mode or a rule allows the call.
"""

from __future__ import annotations

import json
from typing import Any

# Tools worth exposing: what an MCP client (an editor, another agent) would call.
DEFAULT_EXPOSED = (
    "read_file",
    "write_file",
    "edit_file",
    "delete_file",
    "glob",
    "grep",
    "bash",
    "web_fetch",
    "web_search",
    "notebook_read",
    "notebook_edit",
    "git",
    "task_list",
    "task_output",
    "task_stop",
    "scratchpad",
)


def build_server(agent, exposed: tuple[str, ...] = DEFAULT_EXPOSED):
    from mcp.server.lowlevel import Server
    from mcp.types import TextContent, Tool

    server = Server("praxis-code")
    tools = {name: agent.session.tools.get(name) for name in exposed}
    tools = {n: t for n, t in tools.items() if t is not None}

    @server.list_tools()
    async def list_tools() -> list[Tool]:
        return [
            Tool(name=t.name, description=t.description, inputSchema=t.input_schema)
            for t in tools.values()
        ]

    @server.call_tool()
    async def call_tool(name: str, arguments: dict[str, Any] | None) -> list[TextContent]:
        if name not in tools:
            raise ValueError(f"unknown tool '{name}'")
        output = await agent.invoke_tool(name, arguments or {}, interactive=False)
        text = output.text
        if output.is_error:
            raise RuntimeError(text)
        if output.metadata:
            text += "\n\n" + json.dumps({"metadata": output.metadata}, default=str)[:4000]
        return [TextContent(type="text", text=text)]

    return server


async def serve_stdio(agent) -> None:
    from mcp.server.stdio import stdio_server

    server = build_server(agent)
    async with stdio_server() as (read, write):
        await server.run(read, write, server.create_initialization_options())
