"""Model Context Protocol: a client for configured servers and a server exposing Praxis tools."""

from praxis.runtime.mcp.client import McpManager, McpTool, project_servers, tool_name

__all__ = ["McpManager", "McpTool", "project_servers", "tool_name"]
