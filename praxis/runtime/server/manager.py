"""Owns live sessions for the servers: creation limits, idle expiry, permission asks."""

from __future__ import annotations

import asyncio
import contextlib
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from praxis.runtime.agent import Agent, build_agent
from praxis.runtime.config.loader import LoadedSettings
from praxis.runtime.kernel.errors import RuntimeFault
from praxis.runtime.models.base import ModelClient
from praxis.runtime.permissions import Answer, PermissionRequest, Prompter


class SessionLimit(RuntimeFault):
    pass


class UnknownSession(RuntimeFault):
    pass


class DirectoryNotAllowed(RuntimeFault):
    pass


class RemotePrompter(Prompter):
    """Waits for a client to answer; an unanswered ask is a denial, never a hang."""

    def __init__(self, timeout: float) -> None:
        self._timeout = timeout
        self.pending: dict[str, asyncio.Future[Answer]] = {}
        self.info: dict[str, dict[str, str]] = {}  # what each pending request is (for Buddy)

    async def ask(self, request: PermissionRequest) -> Answer:
        future: asyncio.Future[Answer] = asyncio.get_running_loop().create_future()
        self.pending[request.id] = future
        self.info[request.id] = {
            "tool": request.tool,
            "target": request.target,
            "description": request.description,
            "kind": request.kind,
        }
        try:
            return await asyncio.wait_for(future, timeout=self._timeout)
        except TimeoutError:
            return Answer(False, message=f"no answer within {self._timeout:.0f}s")
        finally:
            self.pending.pop(request.id, None)
            self.info.pop(request.id, None)

    def respond(self, request_id: str, answer: Answer) -> bool:
        future = self.pending.get(request_id)
        if future is None or future.done():
            return False
        future.set_result(answer)
        return True


@dataclass
class Managed:
    agent: Agent
    prompter: RemotePrompter
    last_used: float = field(default_factory=time.monotonic)
    events: list[dict] = field(default_factory=list)  # every event of background turns, with seq
    turns: dict[str, dict] = field(default_factory=dict)  # turn id -> {status, final, error}
    _tasks: set = field(default_factory=set)

    def touch(self) -> None:
        self.last_used = time.monotonic()

    def start_background(self, text: str, max_events: int = 5000) -> str:
        """Runs a turn without holding the request open; poll `events`/`turns` for results."""
        turn_id = uuid.uuid4().hex[:10]
        self.turns[turn_id] = {"status": "running", "final": "", "error": None}

        async def run() -> None:
            final, error = "", None
            try:
                async for event in self.agent.handle_input(text):
                    self.events.append(
                        {"seq": len(self.events) + 1, "turn_id": turn_id, **event.to_dict()}
                    )
                    del self.events[:-max_events]
                    if event.kind == "assistant_message" and event.data.get("text"):
                        final = event.data["text"]
                    if event.kind == "error":
                        error = event.data.get("message")
                status = "failed" if error else "completed"
            except asyncio.CancelledError:
                status = "cancelled"
            self.turns[turn_id] = {"status": status, "final": final, "error": error}

        task = asyncio.create_task(run())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return turn_id


class SessionManager:
    def __init__(
        self, loaded: LoadedSettings, model_factory: Callable[[], ModelClient | None] | None = None
    ) -> None:
        self.loaded = loaded
        self._model_factory = model_factory
        self._sessions: dict[str, Managed] = {}
        self._janitor: asyncio.Task | None = None
        self._pumps: dict[str, asyncio.Task] = {}

    # -- registry: sessions survive a daemon restart as "stopped", ready to respawn -- #

    @property
    def registry_path(self) -> Path:
        from praxis.runtime.config import runtime_home

        s = self.settings
        return runtime_home({"PRAXIS_CODE_HOME": s.home} if s.home else {}) / "daemon-sessions.json"

    def registry(self) -> dict[str, dict]:
        import json

        try:
            data = json.loads(self.registry_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _record(self, sid: str, **changes) -> None:
        import json

        data = self.registry()
        entry = {**data.get(sid, {}), **changes, "updated": time.strftime("%Y-%m-%dT%H:%M:%S")}
        data[sid] = entry
        self.registry_path.parent.mkdir(parents=True, exist_ok=True)
        self.registry_path.write_text(json.dumps(data, indent=1), encoding="utf-8")

    def tag(self, sid: str, **meta) -> None:
        """Adds metadata to a session's registry entry (e.g. the Task that started it)."""
        self._record(sid, **meta)

    def forget(self, sid: str) -> None:
        import json

        data = self.registry()
        if data.pop(sid, None) is not None:
            self.registry_path.write_text(json.dumps(data, indent=1), encoding="utf-8")

    def _start_inbox_pump(self, managed: Managed) -> None:
        """Runs what lands in a session's inbox (monitor wakes, scheduled prompts) as turns."""
        agent = managed.agent

        async def pump() -> None:
            while True:
                job_id, prompt = await agent.session.inbox.get()
                while agent.busy:
                    await asyncio.sleep(0.5)
                agent.mark_inbox_consumed(job_id)
                agent.session.services.setdefault("monitor_wakes", set()).discard(
                    str(job_id).removeprefix("monitor:")
                )
                managed.start_background(prompt)

        self._pumps[agent.session.id] = asyncio.create_task(pump())

    async def respawn(self, sid: str) -> Managed:
        entry = self.registry().get(sid)
        if entry is None:
            raise UnknownSession(f"no saved session '{sid}'")
        if sid in self._sessions:
            return self._sessions[sid]
        overrides = None
        if entry.get("origin") == "task":
            # A Task hand-off stays strict when it is reopened.
            from praxis.runtime.server.handoff import STRICT_OVERRIDES

            overrides = STRICT_OVERRIDES
        return await self.create(entry.get("cwd"), entry.get("mode"), sid, overrides=overrides)

    @property
    def settings(self):
        return self.loaded.settings

    def start(self) -> None:
        if self._janitor is None or self._janitor.done():
            self._janitor = asyncio.create_task(self._expire_loop())

    async def stop(self) -> None:
        if self._janitor:
            self._janitor.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._janitor
        for sid in list(self._sessions):
            await self.close(sid)

    def _check_cwd(self, cwd: Path) -> None:
        roots = [Path(r).expanduser().resolve() for r in self.settings.server.allowed_cwd_roots]
        if roots and not any(cwd == r or cwd.is_relative_to(r) for r in roots):
            raise DirectoryNotAllowed(f"{cwd} is outside server.allowed_cwd_roots")

    async def create(
        self,
        cwd: str | None = None,
        mode: str | None = None,
        resume: str | None = None,
        overrides: dict | None = None,
    ) -> Managed:
        self.start()  # lazily, so a manager mounted inside another app still expires sessions
        await self._expire_once()
        if len(self._sessions) >= self.settings.server.max_sessions:
            raise SessionLimit(f"server.max_sessions ({self.settings.server.max_sessions}) reached")
        roots = [Path(r).expanduser().resolve() for r in self.settings.server.allowed_cwd_roots]
        # Default to the confined workspace when there is one, not the server's own folder.
        default = roots[0] if roots else Path.cwd().resolve()
        resolved = Path(cwd).expanduser().resolve() if cwd else default
        if not resolved.is_dir():
            raise RuntimeFault(f"cwd is not a directory: {resolved}")
        self._check_cwd(resolved)
        prompter = RemotePrompter(self.settings.server.permission_timeout_seconds)
        model = self._model_factory() if self._model_factory else None
        settings = self.settings
        if overrides:
            # Per-session configuration, e.g. a stricter permission mode for one client.
            from praxis.runtime.config.loader import _merge

            merged = _merge(self.settings.model_dump(), overrides, "session", {})
            try:
                settings = type(self.settings).model_validate(merged)
            except Exception as exc:  # noqa: BLE001 - pydantic ValidationError
                raise RuntimeFault(f"invalid session settings: {exc}") from exc
            if settings.permissions.mode == "bypass" and not self.settings.permissions.allow_bypass:
                raise RuntimeFault("bypass cannot be enabled per session unless the server allows")
            if settings.server != self.settings.server:
                raise RuntimeFault("server settings cannot be changed per session")
        agent = await build_agent(
            settings,
            resolved,
            model=model,
            prompter=prompter,
            session_id=resume,
            resume=bool(resume),
            mode=mode,
        )
        agent.session.services["config_sources"] = self.loaded.sources
        managed = Managed(agent, prompter)
        self._sessions[agent.session.id] = managed
        self._start_inbox_pump(managed)
        self._record(
            agent.session.id,
            cwd=str(agent.session.cwd),
            mode=agent.session.permissions.mode,
            status="running",
        )
        return managed

    def get(self, session_id: str) -> Managed:
        managed = self._sessions.get(session_id)
        if managed is None:
            raise UnknownSession(f"no session '{session_id}'")
        managed.touch()
        return managed

    def list(self) -> list[str]:
        return sorted(self._sessions)

    async def close(self, session_id: str) -> bool:
        managed = self._sessions.pop(session_id, None)
        if managed is None:
            return False
        pump = self._pumps.pop(session_id, None)
        if pump:
            pump.cancel()
        self._record(session_id, status="stopped")
        managed.agent.cancel()
        with contextlib.suppress(Exception):
            await managed.agent.close()
        return True

    async def _expire_once(self) -> None:
        cutoff = time.monotonic() - self.settings.server.idle_ttl_seconds
        for sid, managed in list(self._sessions.items()):
            if managed.last_used < cutoff and not managed.agent._busy.locked():
                await self.close(sid)

    async def _expire_loop(self) -> None:
        while True:
            await asyncio.sleep(max(1, min(60, self.settings.server.idle_ttl_seconds / 4)))
            await self._expire_once()
