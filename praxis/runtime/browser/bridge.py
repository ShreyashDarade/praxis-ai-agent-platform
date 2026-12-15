"""The Praxis side of the browser bridge.

    Praxis tools  <->  BrowserBridge (named pipe server, this process)
                  <->  native host (spawned by Chrome/Edge, one per browser)
                  <->  Praxis browser extension (MV3 service worker)

The pipe is \\\\.\\pipe\\praxis-browser-<id>, where <id> comes from the Praxis home folder,
so two Praxis installs never cross. Every connection must pass the multiprocessing HMAC
challenge with the key in <home>/browser/bridge.key (readable only by this user), so other
local programs cannot drive the browser through Praxis or pose as the extension.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import itertools
import os
import secrets
import threading
import time
from dataclasses import dataclass, field
from multiprocessing.connection import Connection, Listener
from pathlib import Path
from typing import Any

PIPE_PREFIX = r"\\.\pipe\praxis-browser-"


def bridge_dir(home: str | Path) -> Path:
    return Path(home) / "browser"


def pipe_address(home: str | Path) -> str:
    digest = hashlib.sha256(str(Path(home).resolve()).lower().encode()).hexdigest()[:12]
    return PIPE_PREFIX + digest


def bridge_key(home: str | Path, create: bool = True) -> bytes:
    path = bridge_dir(home) / "bridge.key"
    try:
        return bytes.fromhex(path.read_text(encoding="ascii").strip())
    except (OSError, ValueError):
        if not create:
            raise
    path.parent.mkdir(parents=True, exist_ok=True)
    key = secrets.token_hex(32)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(key, encoding="ascii")
    with contextlib.suppress(OSError):
        os.chmod(tmp, 0o600)
    tmp.replace(path)
    return bytes.fromhex(key)


@dataclass
class BrowserLink:
    conn: Connection
    id: str
    browser: str = "browser"
    version: str = ""
    connected_at: float = field(default_factory=time.time)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def send(self, message: dict[str, Any]) -> None:
        with self.lock:
            self.conn.send(message)


class BrowserBridge:
    """One per process and home folder. Thread-based, so it works under any event loop."""

    _instances: dict[str, BrowserBridge] = {}
    _guard = threading.Lock()

    @classmethod
    def for_home(cls, home: str | Path) -> BrowserBridge:
        key = str(Path(home).resolve()).lower()
        with cls._guard:
            bridge = cls._instances.get(key)
            if bridge is None:
                bridge = cls._instances[key] = cls(home)
            return bridge

    def __init__(self, home: str | Path) -> None:
        self.home = Path(home)
        self.address = pipe_address(home)
        self.links: dict[str, BrowserLink] = {}
        self.active: str | None = None
        self.listener: Listener | None = None
        self.error: str | None = None
        self.events: list[dict[str, Any]] = []  # what the extension reported (stop, shortcuts)
        self._waiters: dict[str, tuple[asyncio.AbstractEventLoop, asyncio.Future]] = {}
        self._ids = itertools.count(1)
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    # -- lifecycle ----------------------------------------------------------------- #

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        with self._lock:
            if self.running:
                return
            key = bridge_key(self.home)
            try:
                self.listener = Listener(self.address, family="AF_PIPE", authkey=key)
            except OSError as exc:
                self.error = f"could not open the browser pipe: {exc}"
                return
            self.error = None
            self._thread = threading.Thread(target=self._accept, name="praxis-browser", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        listener, self.listener = self.listener, None
        for link in list(self.links.values()):
            with contextlib.suppress(OSError):
                link.conn.close()
        self.links.clear()
        if listener is not None:
            with contextlib.suppress(OSError):
                listener.close()

    def _accept(self) -> None:
        while self.listener is not None:
            try:
                conn = self.listener.accept()
            except (OSError, EOFError):
                if self.listener is None:
                    return
                continue  # a client that failed the HMAC challenge
            except Exception:  # noqa: BLE001 - AuthenticationError and friends: keep serving
                continue
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn: Connection) -> None:
        link: BrowserLink | None = None
        try:
            while True:
                message = conn.recv()
                if not isinstance(message, dict):
                    continue
                kind = message.get("type")
                if kind == "hello":
                    link = BrowserLink(
                        conn,
                        id=f"{message.get('browser', 'browser')}-{next(self._ids)}",
                        browser=str(message.get("browser", "browser")),
                        version=str(message.get("version", "")),
                    )
                    self.links[link.id] = link
                    if self.active not in self.links:
                        self.active = link.id
                elif kind == "result":
                    self._resolve(str(message.get("id")), message)
                elif kind == "event":
                    self.events.append({**message, "at": time.time(), "link": link and link.id})
                    del self.events[:-100]
        except (EOFError, OSError):
            pass
        finally:
            with contextlib.suppress(OSError):
                conn.close()
            if link is not None:
                self.links.pop(link.id, None)
                if self.active == link.id:
                    self.active = next(iter(self.links), None)
                for rid, (loop, fut) in list(self._waiters.items()):
                    if rid.startswith(link.id + ":"):
                        loop.call_soon_threadsafe(_fail, fut, "the browser disconnected")

    def _resolve(self, rid: str, message: dict[str, Any]) -> None:
        waiter = self._waiters.pop(rid, None)
        if waiter is not None:
            loop, fut = waiter
            loop.call_soon_threadsafe(_settle, fut, message)

    # -- calls --------------------------------------------------------------------- #

    def status(self) -> dict[str, Any]:
        return {
            "listening": self.running,
            "error": self.error,
            "address": self.address,
            "active": self.active,
            "browsers": [
                {"id": link.id, "browser": link.browser, "version": link.version,
                 "connected_at": link.connected_at, "active": link.id == self.active}
                for link in self.links.values()
            ],
        }  # fmt: skip

    def switch(self, link_id: str) -> None:
        if link_id not in self.links:
            raise KeyError(link_id)
        self.active = link_id

    async def call(self, tool: str, args: dict[str, Any], timeout: float = 60.0) -> dict[str, Any]:
        self.start()
        link = self.links.get(self.active or "")
        if link is None:
            raise ConnectionError(
                "no browser is connected: install the Praxis extension, open Chrome or Edge, "
                "and turn on the bridge in Praxis Settings"
            )
        loop = asyncio.get_running_loop()
        fut: asyncio.Future = loop.create_future()
        rid = f"{link.id}:{next(self._ids)}"
        self._waiters[rid] = (loop, fut)
        try:
            await asyncio.to_thread(
                link.send, {"type": "call", "id": rid, "tool": tool, "args": args}
            )
            message = await asyncio.wait_for(fut, timeout)
        except TimeoutError:
            raise TimeoutError(f"the browser did not answer {tool} within {timeout:.0f}s") from None
        finally:
            self._waiters.pop(rid, None)
        if not message.get("ok"):
            raise RuntimeError(str(message.get("error") or "the browser refused"))
        result = message.get("result")
        return result if isinstance(result, dict) else {"text": str(result)}


def _settle(fut: asyncio.Future, message: dict[str, Any]) -> None:
    if not fut.done():
        fut.set_result(message)


def _fail(fut: asyncio.Future, reason: str) -> None:
    if not fut.done():
        fut.set_result({"ok": False, "error": reason})
