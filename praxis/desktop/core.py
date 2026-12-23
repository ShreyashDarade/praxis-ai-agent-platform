"""The Praxis desktop core: the whole platform in one process, spoken to over stdin/stdout.

The desktop shell (Tauri) starts this module from its bundled Python and exchanges JSON
lines with it. There is no HTTP server: each request is handed straight to the ASGI app
in-process and the response (streamed, for live turns) comes back over stdout.

    shell -> core   {"id": "r1", "method": "GET", "path": "/me", "headers": {}, "body": "<b64>"}
    core -> shell   {"id": "r1", "type": "head", "status": 200, "headers": {...}}
                    {"id": "r1", "type": "chunk", "data": "<b64>"}      (zero or more)
                    {"id": "r1", "type": "end"}
    core -> shell   {"type": "ready", "data_dir": "...", "version": "..."}  (once, at start)
    core -> shell   {"type": "log", "message": "..."}                       (startup progress)

On first start it creates the data folder (%LOCALAPPDATA%/Praxis), starts the embedded
PostgreSQL (pgserver, bound to localhost inside the bundle), applies the schema, and creates
a local administrator whose API key is kept encrypted for this Windows user (DPAPI). The
shell never sees the key: the core adds it to every request.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import os
import shutil
import sys
import time
from pathlib import Path
from typing import Any

OUT_LOCK: asyncio.Lock | None = None
_STDOUT = None  # the protocol channel: a private copy of the real stdout (see claim_stdout)


def claim_stdout() -> None:
    """Keeps fd 1 for the protocol only: libraries that print (structlog, progress bars,
    native code) write to fd 1 too, so move the real stdout aside and point fd 1 at stderr."""
    global _STDOUT
    sys.stdout.flush()
    protocol_fd = os.dup(1)
    os.dup2(2, 1)
    _STDOUT = os.fdopen(protocol_fd, "wb", buffering=0)
    sys.stdout = sys.stderr


def data_dir() -> Path:
    base = os.environ.get("PRAXIS_DESKTOP_HOME")
    if base:
        return Path(base)
    if os.name == "nt":
        # Not "Praxis": that is where the installer puts the program. Data lives under the
        # bundle id, which the uninstaller's "delete app data" option clears.
        local = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
        return local / "ai.praxis.desktop"
    return Path.home() / ".local" / "share" / "praxis"


async def emit(message: dict[str, Any]) -> None:
    line = (json.dumps(message, separators=(",", ":")) + "\n").encode("utf-8")
    assert OUT_LOCK is not None
    async with OUT_LOCK:
        _STDOUT.write(line)
        _STDOUT.flush()


async def log(text: str) -> None:
    await emit({"type": "log", "message": text})


# ------------------------------------------------------------------ boot


def start_postgres(root: Path) -> str:
    import pgserver

    pgdata = root / "pgdata"
    pid = pgdata / "postmaster.pid"
    if pid.exists():
        try:
            os.kill(int(pid.read_text().splitlines()[0]), 0)
        except (OSError, ValueError, IndexError):
            pid.unlink(missing_ok=True)  # a stale lock from a crashed run
    # Stopped when the app exits (an app should not leave a database running behind it).
    server = pgserver.get_server(pgdata, cleanup_mode="stop")
    uri = server.get_uri()
    host_port = uri.split("@", 1)[1].split("/", 1)[0]
    return f"postgresql://postgres@{host_port}"


async def ensure_database(base: str, name: str) -> None:
    import asyncpg

    conn = await asyncpg.connect(f"{base}/postgres")
    try:
        exists = await conn.fetchval("SELECT 1 FROM pg_database WHERE datname = $1", name)
        if not exists:
            await conn.execute(f'CREATE DATABASE "{name}"')
    finally:
        await conn.close()


def configure_environment(root: Path, db_url: str) -> None:
    workspace = Path(os.environ.get("PRAXIS_DESKTOP_WORKSPACE") or Path.home() / "Praxis")
    workspace.mkdir(parents=True, exist_ok=True)
    defaults = {
        "PRAXIS_DATABASE_URL": f"{db_url.replace('postgresql://', 'postgresql+asyncpg://')}/praxis",
        "PRAXIS_DB_SHARED_ENGINE": "true",
        "PRAXIS_BLOB_STORE_ROOT": str(root / "blobs"),
        "PRAXIS_AUTH_ENABLED": "true",
        "PRAXIS_CODE_API_ENABLED": "true",
        "PRAXIS_CODE_API_WORKSPACE": str(workspace),
        "PRAXIS_CODE_HOME": str(root / "code"),
        "PRAXIS_WEB_TOOLS_ENABLED": "true",
        "PRAXIS_DESKTOP": "1",
    }
    for key, value in defaults.items():
        os.environ.setdefault(key, value)
    seed_models(root)
    # Platform models chosen on the Settings page (written by the code API next to its home).
    chosen = root / "code" / "platform-models.json"
    if "PRAXIS_LLM_MODEL_OVERRIDES" not in os.environ and chosen.is_file():
        os.environ["PRAXIS_LLM_MODEL_OVERRIDES"] = chosen.read_text(encoding="utf-8")
    # Stored model keys (praxis code auth login, or the desktop Settings page) fill unset vars.
    with contextlib.suppress(Exception):
        from praxis.runtime.cli.credentials import Credentials

        Credentials(root / "code").export_env()


def seed_models(root: Path) -> None:
    """The embedding model ships inside the app (runtime/hf), so knowledge search works
    offline from the first start. It is copied once into the app's data folder, which is
    also where any other model Praxis needs is cached."""
    os.environ.setdefault("HF_HOME", str(root / "hf"))
    bundled = Path(sys.executable).resolve().parent / "hf"
    target = Path(os.environ["HF_HOME"])
    if not bundled.is_dir():
        return
    for model in (bundled / "hub").glob("models--*"):
        if not (target / "hub" / model.name).exists():
            shutil.copytree(model, target / "hub" / model.name)


async def ensure_local_admin(root: Path) -> str:
    """The desktop's own administrator; its key is stored encrypted, never shown."""
    from praxis.config import Settings
    from praxis.persistence.db import PostgresStore
    from praxis.runtime.cli.credentials import Credentials
    from praxis.security import provisioning

    cred = Credentials(root / "code")
    stored = (cred.load().get("desktop_admin") or {}).get("key")
    if stored:
        return stored
    store = PostgresStore(Settings())
    try:
        tenant = await provisioning.ensure_default_tenant(store)
        user = await provisioning.create_user(
            store,
            tenant_id=tenant.id,
            email="you@desktop.local",
            display_name="You",
            roles=["admin"],
        )
        plaintext, _ = await provisioning.issue_api_key(store, user_id=user.id, name="desktop")
    finally:
        await store.dispose()
    cred.set("desktop_admin", plaintext)
    return plaintext


# ------------------------------------------------------------------ the in-process bridge


class Bridge:
    def __init__(self, app, api_key: str) -> None:
        self.app = app
        self.api_key = api_key
        self.tasks: dict[str, asyncio.Task] = {}

    async def handle(self, req: dict[str, Any]) -> None:
        rid = str(req.get("id"))
        try:
            await self._call(rid, req)
        except asyncio.CancelledError:
            await emit({"id": rid, "type": "end", "cancelled": True})
        except Exception as exc:  # noqa: BLE001 - every request gets an answer
            await emit(
                {
                    "id": rid,
                    "type": "head",
                    "status": 500,
                    "headers": {"content-type": "application/json"},
                }
            )
            body = json.dumps({"detail": f"desktop bridge: {type(exc).__name__}: {exc}"})
            await emit(
                {"id": rid, "type": "chunk", "data": base64.b64encode(body.encode()).decode()}
            )
            await emit({"id": rid, "type": "end"})
        finally:
            self.tasks.pop(rid, None)

    async def _call(self, rid: str, req: dict[str, Any]) -> None:
        raw_path = str(req.get("path", "/"))
        path, _, query = raw_path.partition("?")
        headers = {k.lower(): str(v) for k, v in (req.get("headers") or {}).items()}
        headers.setdefault("x-api-key", self.api_key)
        headers.setdefault("host", "praxis.desktop")
        body = base64.b64decode(req.get("body") or "")
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": str(req.get("method", "GET")).upper(),
            "scheme": "http",
            "path": path,
            "raw_path": path.encode(),
            "query_string": query.encode(),
            "root_path": "",
            "headers": [(k.encode(), v.encode()) for k, v in headers.items()],
            "client": ("127.0.0.1", 0),
            "server": ("praxis.desktop", 80),
        }
        sent_body = False
        disconnected = asyncio.Event()

        async def receive():
            nonlocal sent_body
            if not sent_body:
                sent_body = True
                return {"type": "http.request", "body": body, "more_body": False}
            await disconnected.wait()
            return {"type": "http.disconnect"}

        async def send(message):
            if message["type"] == "http.response.start":
                await emit(
                    {
                        "id": rid,
                        "type": "head",
                        "status": message["status"],
                        "headers": {k.decode(): v.decode() for k, v in message.get("headers", [])},
                    }
                )
            elif message["type"] == "http.response.body":
                chunk = message.get("body", b"")
                if chunk:
                    await emit(
                        {"id": rid, "type": "chunk", "data": base64.b64encode(chunk).decode()}
                    )

        try:
            await self.app(scope, receive, send)
        finally:
            disconnected.set()
        await emit({"id": rid, "type": "end"})

    def cancel(self, rid: str) -> None:
        task = self.tasks.get(rid)
        if task:
            task.cancel()


async def read_lines(stream) -> asyncio.Queue:
    """stdin lines on a thread (works for pipes on Windows, where asyncio cannot)."""
    queue: asyncio.Queue = asyncio.Queue()
    loop = asyncio.get_running_loop()

    def pump() -> None:
        for raw in stream:
            loop.call_soon_threadsafe(queue.put_nowait, raw)
        loop.call_soon_threadsafe(queue.put_nowait, None)

    import threading

    threading.Thread(target=pump, daemon=True).start()
    return queue


async def main() -> int:
    global OUT_LOCK
    OUT_LOCK = asyncio.Lock()
    root = data_dir()
    root.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    await log("starting the database")
    base = await asyncio.to_thread(start_postgres, root)
    await ensure_database(base, "praxis")
    configure_environment(root, base)
    await log("preparing the schema")
    from praxis.migrations import embedded

    ran = await embedded.apply(f"{base}/praxis")
    if ran:
        await log(f"applied {len(ran)} schema change(s)")
    api_key = await ensure_local_admin(root)
    await log("loading the platform")
    from praxis.api.main import app

    bridge = Bridge(app, api_key)
    async with app.router.lifespan_context(app):
        await emit(
            {
                "type": "ready",
                "data_dir": str(root),
                "seconds": round(time.monotonic() - started, 1),
            }
        )
        lines = await read_lines(sys.stdin.buffer)
        while True:
            raw = await lines.get()
            if raw is None:
                break
            try:
                req = json.loads(raw)
            except ValueError:
                continue
            if req.get("type") == "cancel":
                bridge.cancel(str(req.get("id")))
                continue
            rid = str(req.get("id"))
            bridge.tasks[rid] = asyncio.create_task(bridge.handle(req))
        for task in list(bridge.tasks.values()):
            task.cancel()
    return 0


def run() -> None:
    # Logs go to stderr / a file; stdout carries only the protocol.
    import logging

    logging.basicConfig(level=logging.WARNING, stream=sys.stderr)
    claim_stdout()
    try:
        sys.exit(asyncio.run(main()))
    except KeyboardInterrupt:
        sys.exit(0)


if __name__ == "__main__":
    run()

