"""JSON-RPC 2.0 over stdio, one JSON object per line: the protocol an IDE extension speaks.

  initialize                         -> {name, protocol, capabilities}
  session/new     {cwd?,mode?,resume?} -> {session_id}
  session/prompt  {session_id,text}  -> streams `session/event` notifications, then
                                        responds {stop: "end"} when the turn finishes
  session/cancel  {session_id}       -> {ok}
  permission/respond {session_id,request_id,allow,remember?,message?} -> {ok}
  session/close   {session_id}       -> {ok}
  shutdown                           -> {ok}, then the server exits

Only protocol messages go to stdout; diagnostics go to stderr. Requests run
concurrently, so `permission/respond` can be answered while a prompt is in flight.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import sys
from typing import Any

from praxis.runtime.config.loader import LoadedSettings
from praxis.runtime.kernel.errors import RuntimeFault
from praxis.runtime.permissions import Answer
from praxis.runtime.server.manager import SessionManager

PARSE_ERROR, INVALID_REQUEST, METHOD_NOT_FOUND, INVALID_PARAMS, SERVER_ERROR = (
    -32700,
    -32600,
    -32601,
    -32602,
    -32000,
)


class RpcError(Exception):
    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code


class StdioServer:
    def __init__(self, manager: SessionManager, reader, writer) -> None:
        self._manager = manager
        self._read = reader
        self._write_raw = writer
        self._lock = asyncio.Lock()
        self._tasks: set[asyncio.Task] = set()
        self._stop = asyncio.Event()

    async def _send(self, payload: dict[str, Any]) -> None:
        async with self._lock:
            self._write_raw(json.dumps(payload, default=str) + "\n")

    async def _reply(self, request_id: Any, result: Any) -> None:
        await self._send({"jsonrpc": "2.0", "id": request_id, "result": result})

    async def _fail(self, request_id: Any, code: int, message: str) -> None:
        await self._send(
            {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}
        )

    async def serve(self) -> None:
        stopper = asyncio.create_task(self._stop.wait())
        reader: asyncio.Task | None = None
        while not self._stop.is_set():
            reader = reader or asyncio.create_task(self._read())
            await asyncio.wait({reader, stopper}, return_when=asyncio.FIRST_COMPLETED)
            if self._stop.is_set() and not reader.done():
                break  # shutdown requested while waiting for the next line
            line, reader = reader.result(), None
            if not line:  # EOF: the client went away
                break
            line = line.strip()
            if not line:
                continue
            try:
                message = json.loads(line)
            except json.JSONDecodeError:
                await self._fail(None, PARSE_ERROR, "invalid JSON")
                continue
            if not isinstance(message, dict) or "method" not in message:
                await self._fail(
                    message.get("id") if isinstance(message, dict) else None,
                    INVALID_REQUEST,
                    "expected an object with a 'method'",
                )
                continue
            task = asyncio.create_task(self._handle(message))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
        stopper.cancel()
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    async def _handle(self, message: dict[str, Any]) -> None:
        request_id, method = message.get("id"), message["method"]
        params = message.get("params")
        if params is None:
            params = {}  # absent is fine; present-but-wrong-type is not
        if not isinstance(params, dict):
            await self._fail(request_id, INVALID_PARAMS, "params must be an object")
            return
        try:
            result = await self._dispatch(method, params)
        except RpcError as exc:
            await self._fail(request_id, exc.code, str(exc))
        except RuntimeFault as exc:
            await self._fail(request_id, SERVER_ERROR, str(exc))
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - one bad request must not kill the server
            print(f"internal error in {method}: {exc!r}", file=sys.stderr)
            await self._fail(request_id, SERVER_ERROR, f"internal error: {type(exc).__name__}")
        else:
            if request_id is not None:  # a request without an id is a notification
                await self._reply(request_id, result)

    @staticmethod
    def _need(params: dict[str, Any], key: str) -> Any:
        if key not in params:
            raise RpcError(INVALID_PARAMS, f"missing parameter '{key}'")
        return params[key]

    async def _dispatch(self, method: str, p: dict[str, Any]) -> Any:
        if method == "initialize":
            return {
                "name": "praxis-code",
                "protocol": 1,
                "capabilities": ["prompt", "cancel", "permissions", "resume"],
            }
        if method == "session/new":
            managed = await self._manager.create(p.get("cwd"), p.get("mode"), p.get("resume"))
            return {"session_id": managed.agent.session.id}
        if method == "session/prompt":
            sid, text = self._need(p, "session_id"), self._need(p, "text")
            if not isinstance(text, str) or not text.strip():
                raise RpcError(INVALID_PARAMS, "'text' must be a non-empty string")
            agent = self._manager.get(sid).agent
            if agent._busy.locked():
                raise RpcError(SERVER_ERROR, "the session is already running a turn")
            async for event in agent.handle_input(text):
                await self._send(
                    {
                        "jsonrpc": "2.0",
                        "method": "session/event",
                        "params": {
                            "session_id": sid,
                            "event": {"kind": event.kind, "data": event.data},
                        },
                    }
                )
            return {"stop": "end"}
        if method == "session/cancel":
            self._manager.get(self._need(p, "session_id")).agent.cancel()
            return {"ok": True}
        if method == "permission/respond":
            managed = self._manager.get(self._need(p, "session_id"))
            ok = managed.prompter.respond(
                self._need(p, "request_id"),
                Answer(
                    bool(self._need(p, "allow")), bool(p.get("remember")), str(p.get("message", ""))
                ),
            )
            if not ok:
                raise RpcError(INVALID_PARAMS, "no pending permission request with that id")
            return {"ok": True}
        if method == "session/close":
            return {"ok": await self._manager.close(self._need(p, "session_id"))}
        if method == "shutdown":
            self._stop.set()
            return {"ok": True}
        raise RpcError(METHOD_NOT_FOUND, f"unknown method '{method}'")


async def serve_stdio(loaded: LoadedSettings, model_factory=None, *, hard_exit: bool = True) -> int:
    manager = SessionManager(loaded, model_factory)
    manager.start()

    async def read() -> str:
        return await asyncio.to_thread(sys.stdin.readline)

    def write(text: str) -> None:
        sys.stdout.write(text)
        sys.stdout.flush()

    server = StdioServer(manager, read, write)
    try:
        await server.serve()
    finally:
        with contextlib.suppress(Exception):
            await manager.stop()
    if hard_exit:
        # A thread blocked in sys.stdin.readline() cannot be interrupted, and the interpreter
        # would wait for it forever. Everything is already closed, so leave now.
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(0)
    return 0
