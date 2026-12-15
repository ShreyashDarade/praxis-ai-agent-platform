"""The local daemon: background sessions that outlive the terminal.

`praxis code --bg "prompt"` starts (if needed) a daemon (`praxis code serve` on
127.0.0.1 with a random token, recorded in <home>/daemon.json) and runs the prompt in a
session there. `agents`, `attach`, `logs`, `stop`, `respawn` and `rm` talk to it.
"""

from __future__ import annotations

import json
import os
import secrets
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import httpx

TOKEN_ENV = "PRAXIS_CODE_DAEMON_TOKEN"


def _home(settings) -> Path:
    from praxis.runtime.config import runtime_home

    return runtime_home({"PRAXIS_CODE_HOME": settings.home} if settings.home else {})


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class Daemon:
    def __init__(self, settings) -> None:
        self.settings = settings
        self.file = _home(settings) / "daemon.json"

    def info(self) -> dict[str, Any] | None:
        try:
            return json.loads(self.file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def client(self, info: dict[str, Any] | None = None) -> httpx.Client:
        info = info or self.info() or {}
        return httpx.Client(
            base_url=f"http://127.0.0.1:{info.get('port', 0)}",
            headers={"Authorization": f"Bearer {info.get('token', '')}"},
            timeout=30,
        )

    def alive(self) -> bool:
        info = self.info()
        if not info:
            return False
        try:
            with self.client(info) as c:
                return c.get("/v1/sessions").status_code == 200
        except httpx.HTTPError:
            return False

    def ensure(self, cwd: str | None = None, host: str = "127.0.0.1") -> dict[str, Any]:
        if self.alive() and (self.info() or {}).get("host", "127.0.0.1") == host:
            return self.info() or {}
        if self.alive():
            self.shutdown()
        port, token = _free_port(), secrets.token_urlsafe(24)
        log = _home(self.settings) / "daemon.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        env = {**os.environ, TOKEN_ENV: token}
        args = [
            sys.executable,
            "-m",
            "praxis.runtime",
            "serve",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--set",
            f"server.auth_token_env={TOKEN_ENV}",
        ]
        if self.settings.home:
            env["PRAXIS_CODE_HOME"] = self.settings.home
        flags = 0
        if os.name == "nt":
            flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
        with log.open("ab") as out:
            proc = subprocess.Popen(  # noqa: S603 - our own interpreter and module
                args,
                cwd=cwd or os.getcwd(),
                env=env,
                stdout=out,
                stderr=out,
                stdin=subprocess.DEVNULL,
                creationflags=flags,
                start_new_session=os.name != "nt",
            )
        info = {"port": port, "token": token, "pid": proc.pid, "started": time.time(), "host": host}
        self.file.write_text(json.dumps(info), encoding="utf-8")
        with __import__("contextlib").suppress(OSError):
            os.chmod(self.file, 0o600)
        for _ in range(120):
            if self.alive():
                return info
            time.sleep(0.25)
        raise RuntimeError(f"the daemon did not start; see {log}")

    def shutdown(self) -> bool:
        info = self.info()
        if not info:
            return False
        try:
            if os.name == "nt":
                subprocess.run(
                    ["taskkill", "/PID", str(info["pid"]), "/T", "/F"],
                    capture_output=True,
                    check=False,
                )
            else:
                os.kill(info["pid"], 15)
        except OSError:
            pass
        self.file.unlink(missing_ok=True)
        return True


def start_background(
    settings,
    cwd: str | None,
    prompt: str,
    *,
    mode: str | None,
    name: str | None,
    worktree: str | None = None,
) -> dict[str, Any]:
    daemon = Daemon(settings)
    daemon.ensure(cwd)
    with daemon.client() as c:
        created = c.post(
            "/v1/sessions", json={"cwd": str(Path(cwd or ".").resolve()), "mode": mode}
        )
        created.raise_for_status()
        sid = created.json()["id"]
        if name:
            c.patch(f"/v1/sessions/{sid}", json={"title": name})
        if worktree:
            c.post(
                f"/v1/sessions/{sid}/tools/enter_worktree",
                json={"args": {"name": worktree}, "approved": True},
            )
        turn = c.post(f"/v1/sessions/{sid}/messages", json={"text": prompt, "background": True})
        turn.raise_for_status()
        return {"id": sid, "turn_id": turn.json()["turn_id"]}


def render_event(event: dict[str, Any]) -> str | None:
    kind, data = event.get("kind"), event.get("data", {})
    if kind == "assistant_message" and data.get("text"):
        return f"● {data['text']}"
    if kind == "tool_start":
        return f"  ⏺ {data.get('description') or data.get('name')}"
    if kind == "tool_result" and data.get("is_error"):
        return f"  ✗ {str(data.get('output', ''))[:200]}"
    if kind == "permission_request":
        return f"? {data.get('tool')}: {data.get('description')} ({data.get('reason')})"
    if kind == "error":
        return f"error: {data.get('message')}"
    if kind == "turn_end":
        return "— turn finished"
    if kind == "command_output":
        return str(data.get("text", ""))
    return None


def lan_address() -> str:
    """This machine's address on the local network (no traffic is sent)."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        try:
            sock.connect(("10.255.255.255", 1))
            return sock.getsockname()[0]
        except OSError:
            return "127.0.0.1"
