"""Built-in tools for MCP server resources (MCP tools themselves join the session directly)."""

from __future__ import annotations

from typing import Any

from praxis.runtime.kernel.types import ToolOutput
from praxis.runtime.tools.base import Category, Tool, ToolContext, register_tool


@register_tool
class McpListResources(Tool):
    name = "mcp_list_resources"
    category = Category.READ
    description = "List the resources (files, records, documents) that connected MCP servers offer."
    input_schema = {
        "type": "object",
        "properties": {"server": {"type": "string", "description": "limit to one server"}},
    }

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
        manager = ctx.services.get("mcp")
        if manager is None:
            return ToolOutput("no MCP servers are configured", is_error=True)
        rows = []
        for state in manager.servers.values():
            if args.get("server") and state.name != args["server"]:
                continue
            for r in state.resources:
                rows.append(f"{state.name}  {r['uri']}  {r.get('name') or ''}")
        return ToolOutput("\n".join(rows) or "no resources", metadata={"count": len(rows)})


@register_tool
class McpReadResource(Tool):
    name = "mcp_read_resource"
    category = Category.READ
    description = "Read one resource from an MCP server by its URI."
    input_schema = {
        "type": "object",
        "properties": {"server": {"type": "string"}, "uri": {"type": "string"}},
        "required": ["server", "uri"],
    }

    def match_target(self, args: dict[str, Any]) -> str:
        return f"{args.get('server', '')}/{args.get('uri', '')}"

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
        manager = ctx.services.get("mcp")
        if manager is None:
            return ToolOutput("no MCP servers are configured", is_error=True)
        try:
            return await manager.read_resource(str(args["server"]), str(args["uri"]))
        except Exception as exc:  # noqa: BLE001
            return ToolOutput(f"could not read the resource: {exc}", is_error=True)
