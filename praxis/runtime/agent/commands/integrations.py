"""/mcp: see, add, remove and reconnect Model Context Protocol servers."""

from __future__ import annotations

import json
import shlex
from pathlib import Path

from praxis.runtime.agent.commands.router import CommandResult, command
from praxis.runtime.config.schema import McpServerConfig

USAGE = (
    "usage: /mcp [list] | tools <server> | add <name> <command> [args...] | "
    "add-http <name> <url> | remove <name> | reconnect <name>"
)


def project_file(cwd: Path) -> Path:
    return cwd / ".praxis" / "mcp.json"


def _load(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_server(cwd: Path, name: str, entry: dict | None) -> Path:
    """Adds (entry) or removes (None) a server in the project's .praxis/mcp.json."""
    path = project_file(cwd)
    data = _load(path)
    servers = data.setdefault("mcpServers", {})
    if entry is None:
        servers.pop(name, None)
    else:
        servers[name] = entry
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return path


async def connect_new(agent, name: str, cfg: McpServerConfig) -> str:
    from praxis.runtime.mcp import McpManager
    from praxis.runtime.mcp.client import ServerState

    s = agent.session
    manager = s.services.get("mcp") or McpManager(
        s.settings.mcp.model_copy(update={"servers": {}}), s.cwd
    )
    s.services["mcp"] = manager
    manager.servers[name] = ServerState(name, cfg)
    state = await manager.reconnect(name)
    s.tools.remove_prefix(f"mcp__{name}__")
    added = [t for t in manager.tools() if t.server == name and s.tools.add(t)]
    if state.status != "connected":
        return f"saved, but it did not connect: {state.error}"
    return f"connected; {len(added)} tool(s): " + ", ".join(t.name for t in added)


@command("mcp", "MCP servers: " + USAGE.removeprefix("usage: "))
async def mcp_cmd(agent, args):
    s = agent.session
    manager = s.services.get("mcp")
    parts = shlex.split(args, posix=True) if args.strip() else []
    sub = parts[0] if parts else "list"
    if sub == "list":
        rows = manager.status() if manager else []
        if not rows:
            return CommandResult(
                "no MCP servers. Add one with /mcp add <name> <command> [args...] "
                "or put an mcpServers block in .mcp.json"
            )
        lines = [
            f"{r['name']:<16} {r['status']:<10} {r['type']:<5} {len(r['tools']):>3} tools  "
            f"{r['target']}" + (f"\n    error: {r['error']}" if r["error"] else "")
            for r in rows
        ]
        return CommandResult("\n".join(lines))
    if sub == "tools" and len(parts) == 2:
        state = manager.servers.get(parts[1]) if manager else None
        if state is None:
            return CommandResult(f"no MCP server '{parts[1]}'")
        return CommandResult(
            "\n".join(f"{t['name']}: {t['description'][:100]}" for t in state.tools) or "no tools"
        )
    if sub == "add" and len(parts) >= 3:
        name, cmd, rest = parts[1], parts[2], parts[3:]
        entry = {"type": "stdio", "command": cmd, "args": rest}
        path = save_server(s.cwd, name, entry)
        status = await connect_new(agent, name, McpServerConfig.model_validate(entry))
        return CommandResult(f"added '{name}' to {path}: {status}")
    if sub == "add-http" and len(parts) == 3:
        name, url = parts[1], parts[2]
        entry = {"type": "http", "url": url}
        path = save_server(s.cwd, name, entry)
        status = await connect_new(agent, name, McpServerConfig.model_validate(entry))
        return CommandResult(f"added '{name}' to {path}: {status}")
    if sub == "remove" and len(parts) == 2:
        name = parts[1]
        save_server(s.cwd, name, None)
        removed = s.tools.remove_prefix(f"mcp__{name}__")
        if manager and name in manager.servers:
            manager.servers[name].stop.set()
            del manager.servers[name]
        return CommandResult(f"removed '{name}' ({removed} tool(s) dropped)")
    if sub == "reconnect" and len(parts) == 2:
        if not manager or parts[1] not in manager.servers:
            return CommandResult(f"no MCP server '{parts[1]}'")
        return CommandResult(await connect_new(agent, parts[1], manager.servers[parts[1]].config))
    return CommandResult(USAGE)
