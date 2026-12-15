"""lsp: code intelligence from a language server (definitions, references, hover, symbols).

A minimal Language Server Protocol client over stdio. One server per language is started
on first use and kept for the session. Servers come from `tools.lsp.servers`
(extension -> command), else the first one found on PATH:

  .py            pyright-langserver --stdio | pylsp | jedi-language-server
  .ts .tsx .js   typescript-language-server --stdio
  .go            gopls
  .rs            rust-analyzer
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import json
import shutil
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from praxis.runtime.kernel.types import ToolOutput
from praxis.runtime.tools.base import Category, Tool, ToolContext, register_tool

DEFAULT_SERVERS: dict[str, list[list[str]]] = {
    "python": [["pyright-langserver", "--stdio"], ["pylsp"], ["jedi-language-server"]],
    "typescript": [["typescript-language-server", "--stdio"]],
    "go": [["gopls"]],
    "rust": [["rust-analyzer"]],
}
LANGUAGES = {
    ".py": "python",
    ".pyi": "python",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".js": "typescript",
    ".jsx": "typescript",
    ".mjs": "typescript",
    ".go": "go",
    ".rs": "rust",
}
LANGUAGE_IDS = {
    ".py": "python",
    ".pyi": "python",
    ".ts": "typescript",
    ".tsx": "typescriptreact",
    ".js": "javascript",
    ".jsx": "javascriptreact",
    ".mjs": "javascript",
    ".go": "go",
    ".rs": "rust",
}
SYMBOL_KINDS = {
    1: "file",
    2: "module",
    3: "namespace",
    4: "package",
    5: "class",
    6: "method",
    7: "property",
    8: "field",
    9: "constructor",
    10: "enum",
    11: "interface",
    12: "function",
    13: "variable",
    14: "constant",
    22: "enum member",
    23: "struct",
}


def path_to_uri(path: Path) -> str:
    return path.resolve().as_uri()


def uri_to_path(uri: str) -> Path:
    parsed = urlparse(uri)
    raw = unquote(parsed.path)
    if raw.startswith("/") and len(raw) > 2 and raw[2] == ":":  # file:///C:/x on Windows
        raw = raw[1:]
    return Path(raw)


class LspClient:
    def __init__(self, process: asyncio.subprocess.Process, root: Path) -> None:
        self.process = process
        self.root = root
        self.ids = itertools.count(1)
        self.pending: dict[int, asyncio.Future] = {}
        self.opened: dict[str, int] = {}
        self.reader = asyncio.create_task(self._read_loop())

    async def _read_loop(self) -> None:
        stream = self.process.stdout
        assert stream is not None
        try:
            while True:
                headers: dict[str, str] = {}
                while True:
                    line = await stream.readline()
                    if not line:
                        return
                    text = line.decode("ascii", errors="replace").strip()
                    if not text:
                        break
                    key, _, value = text.partition(":")
                    headers[key.lower()] = value.strip()
                body = await stream.readexactly(int(headers.get("content-length", "0")))
                message = json.loads(body)
                if "id" in message and ("result" in message or "error" in message):
                    future = self.pending.pop(message["id"], None)
                    if future and not future.done():
                        future.set_result(message)
                elif "id" in message and "method" in message:
                    # Server-to-client request (configuration, progress): answer politely.
                    await self._send({"jsonrpc": "2.0", "id": message["id"], "result": None})
        except (asyncio.IncompleteReadError, ConnectionError):
            return

    async def _send(self, payload: dict[str, Any]) -> None:
        data = json.dumps(payload).encode("utf-8")
        assert self.process.stdin is not None
        self.process.stdin.write(f"Content-Length: {len(data)}\r\n\r\n".encode() + data)
        await self.process.stdin.drain()

    async def request(self, method: str, params: Any, timeout: float = 30) -> Any:
        rid = next(self.ids)
        future = asyncio.get_running_loop().create_future()
        self.pending[rid] = future
        await self._send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        message = await asyncio.wait_for(future, timeout)
        if "error" in message:
            raise RuntimeError(message["error"].get("message", "language server error"))
        return message.get("result")

    async def notify(self, method: str, params: Any) -> None:
        await self._send({"jsonrpc": "2.0", "method": method, "params": params})

    async def initialize(self) -> None:
        await self.request(
            "initialize",
            {
                "processId": None,
                "rootUri": path_to_uri(self.root),
                "workspaceFolders": [{"uri": path_to_uri(self.root), "name": self.root.name}],
                "capabilities": {
                    "textDocument": {
                        "hover": {"contentFormat": ["markdown", "plaintext"]},
                        "definition": {"linkSupport": True},
                        "documentSymbol": {"hierarchicalDocumentSymbolSupport": True},
                        "callHierarchy": {},
                    },
                    "workspace": {"symbol": {}, "workspaceFolders": True},
                },
            },
            timeout=60,
        )
        await self.notify("initialized", {})

    async def open(self, path: Path) -> str:
        uri = path_to_uri(path)
        text = path.read_text(encoding="utf-8", errors="replace")
        version = self.opened.get(uri)
        if version is None:
            await self.notify(
                "textDocument/didOpen",
                {
                    "textDocument": {
                        "uri": uri,
                        "languageId": LANGUAGE_IDS.get(path.suffix, "plaintext"),
                        "version": 1,
                        "text": text,
                    }
                },
            )
            self.opened[uri] = 1
        else:
            self.opened[uri] = version + 1
            await self.notify(
                "textDocument/didChange",
                {
                    "textDocument": {"uri": uri, "version": version + 1},
                    "contentChanges": [{"text": text}],
                },
            )
        return uri

    async def close(self) -> None:
        with contextlib.suppress(Exception):
            await asyncio.wait_for(self.request("shutdown", None), 5)
            await self.notify("exit", None)
        with contextlib.suppress(Exception):
            self.process.kill()
        self.reader.cancel()


def _server_command(ctx: ToolContext, suffix: str) -> list[str] | None:
    configured = getattr(ctx.settings.tools, "lsp_servers", {}) or {}
    if suffix in configured:
        return configured[suffix].split()
    language = LANGUAGES.get(suffix)
    for candidate in DEFAULT_SERVERS.get(language or "", []):
        if shutil.which(candidate[0]):
            return candidate
    return None


async def _client(ctx: ToolContext, path: Path) -> LspClient:
    clients: dict[str, LspClient] = ctx.services.setdefault("lsp_clients", {})
    command = _server_command(ctx, path.suffix.lower())
    if command is None:
        raise RuntimeError(
            f"no language server for {path.suffix} files; install one (for Python: "
            "pip install python-lsp-server) or set tools.lsp_servers"
        )
    key = command[0]
    client = clients.get(key)
    if client is None or client.process.returncode is not None:
        process = await asyncio.create_subprocess_exec(
            shutil.which(command[0]) or command[0],
            *command[1:],
            cwd=str(ctx.cwd),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        client = LspClient(process, ctx.cwd)
        await client.initialize()
        clients[key] = client
    return client


def _location(ctx: ToolContext, loc: dict[str, Any]) -> str:
    uri = loc.get("uri") or loc.get("targetUri", "")
    rng = loc.get("range") or loc.get("targetSelectionRange") or loc.get("targetRange") or {}
    start = rng.get("start", {})
    path = uri_to_path(uri)
    try:
        shown = str(path.relative_to(ctx.cwd)).replace("\\", "/")
    except ValueError:
        shown = str(path)
    line = start.get("line", 0) + 1
    snippet = ""
    with contextlib.suppress(OSError, IndexError):
        snippet = path.read_text(encoding="utf-8", errors="replace").splitlines()[line - 1].strip()
    return f"{shown}:{line}:{start.get('character', 0) + 1}  {snippet[:120]}"


def _symbols(items: list[dict[str, Any]], depth: int = 0) -> list[str]:
    rows = []
    for item in items or []:
        kind = SYMBOL_KINDS.get(item.get("kind", 0), "symbol")
        rng = (
            item.get("selectionRange")
            or item.get("range")
            or item.get("location", {}).get("range")
            or {}
        )
        line = rng.get("start", {}).get("line", 0) + 1
        rows.append(f"{'  ' * depth}{kind} {item.get('name')} (line {line})")
        rows += _symbols(item.get("children", []), depth + 1)
    return rows


OPERATIONS = (
    "goToDefinition",
    "findReferences",
    "hover",
    "documentSymbol",
    "workspaceSymbol",
    "goToImplementation",
    "prepareCallHierarchy",
    "incomingCalls",
    "outgoingCalls",
)


@register_tool
class Lsp(Tool):
    name = "lsp"
    category = Category.READ
    description = (
        "Code intelligence from a language server: goToDefinition, findReferences, hover, "
        "documentSymbol, workspaceSymbol (needs query), goToImplementation, "
        "prepareCallHierarchy, incomingCalls, outgoingCalls. Positions are 1-based line and "
        "character. More precise than grep for symbols."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "operation": {"type": "string", "enum": list(OPERATIONS)},
            "path": {"type": "string"},
            "line": {"type": "integer"},
            "character": {"type": "integer"},
            "query": {"type": "string", "description": "for workspaceSymbol"},
        },
        "required": ["operation", "path"],
    }

    def match_target(self, args: dict[str, Any]) -> str:
        return str(args.get("path", ""))

    def paths(self, args: dict[str, Any]) -> list[str]:
        return [str(args.get("path", ""))]

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
        op = args["operation"]
        path = ctx.resolve(str(args["path"]))
        if not path.is_file():
            return ToolOutput(f"no such file: {path}", is_error=True)
        try:
            client = await _client(ctx, path)
            uri = await client.open(path)
            pos = {
                "line": max(int(args.get("line") or 1) - 1, 0),
                "character": max(int(args.get("character") or 1) - 1, 0),
            }
            doc = {"textDocument": {"uri": uri}, "position": pos}
            if op == "goToDefinition":
                result = await client.request("textDocument/definition", doc)
            elif op == "goToImplementation":
                result = await client.request("textDocument/implementation", doc)
            elif op == "findReferences":
                result = await client.request(
                    "textDocument/references", {**doc, "context": {"includeDeclaration": True}}
                )
            elif op == "hover":
                result = await client.request("textDocument/hover", doc)
                contents = (result or {}).get("contents", "")
                if isinstance(contents, dict):
                    contents = contents.get("value", "")
                elif isinstance(contents, list):
                    contents = "\n".join(
                        c.get("value", c) if isinstance(c, dict) else c for c in contents
                    )
                return ToolOutput(str(contents).strip() or "no hover information")
            elif op == "documentSymbol":
                result = await client.request(
                    "textDocument/documentSymbol", {"textDocument": {"uri": uri}}
                )
                return ToolOutput("\n".join(_symbols(result)) or "no symbols")
            elif op == "workspaceSymbol":
                result = await client.request("workspace/symbol", {"query": args.get("query", "")})
                rows = [
                    f"{SYMBOL_KINDS.get(s.get('kind', 0), 'symbol')} {s['name']}  "
                    + _location(ctx, s["location"])
                    for s in (result or [])[:50]
                ]
                return ToolOutput("\n".join(rows) or "no matching symbols")
            elif op in ("prepareCallHierarchy", "incomingCalls", "outgoingCalls"):
                items = await client.request("textDocument/prepareCallHierarchy", doc)
                if not items:
                    return ToolOutput("no call hierarchy item at that position")
                if op == "prepareCallHierarchy":
                    return ToolOutput("\n".join(f"{i['name']}  {_location(ctx, i)}" for i in items))
                method = f"callHierarchy/{op}"
                calls = await client.request(method, {"item": items[0]})
                key = "from" if op == "incomingCalls" else "to"
                rows = [f"{c[key]['name']}  {_location(ctx, c[key])}" for c in (calls or [])]
                return ToolOutput("\n".join(rows) or f"no {op}")
            else:
                return ToolOutput(f"unknown operation {op}", is_error=True)
        except TimeoutError:
            return ToolOutput("the language server did not answer in time", is_error=True)
        except Exception as exc:  # noqa: BLE001
            return ToolOutput(f"lsp failed: {exc}", is_error=True)
        locations = result if isinstance(result, list) else ([result] if result else [])
        rows = [_location(ctx, loc) for loc in locations[:100]]
        return ToolOutput("\n".join(rows) or "nothing found", metadata={"count": len(rows)})
