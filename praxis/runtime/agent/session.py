from __future__ import annotations

import asyncio
import json
import secrets
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from praxis.runtime.checkpoints import CheckpointStore, WorktreeManager
from praxis.runtime.config.schema import Settings
from praxis.runtime.hooks import HookRunner
from praxis.runtime.kernel.fs import atomic_write
from praxis.runtime.kernel.types import Event, Message, Usage
from praxis.runtime.memory import MemoryBundle
from praxis.runtime.permissions import PermissionEngine
from praxis.runtime.plugins import PluginManager
from praxis.runtime.scratchpad import ProjectScratchpad
from praxis.runtime.skills import SkillIndex
from praxis.runtime.tasks import Scheduler, TaskManager
from praxis.runtime.tools import ToolSet
from praxis.sandbox.scratchpad import Scratchpad


def new_session_id() -> str:
    return time.strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(2)


@dataclass
class Session:
    """Everything one conversation owns. Built by `agent.factory.build_agent`."""

    id: str
    cwd: Path
    home: Path
    settings: Settings
    directory: Path
    scratch: Scratchpad  # private temp folder for this session
    checkpoints: CheckpointStore
    tasks: TaskManager
    permissions: PermissionEngine
    hooks: HookRunner
    tools: ToolSet
    skills: SkillIndex
    plugins: PluginManager
    memory: MemoryBundle
    scheduler: Scheduler | None = None
    scratchpad: ProjectScratchpad | None = None  # persistent notes across sessions
    worktrees: WorktreeManager | None = None
    messages: list[Message] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)
    last_input_tokens: int = 0
    todos: list[dict[str, Any]] = field(default_factory=list)
    original_cwd: Path | None = None
    previous_mode: str = "default"
    services: dict[str, Any] = field(default_factory=dict)
    inbox: asyncio.Queue = field(default_factory=asyncio.Queue)  # scheduled prompts waiting to run
    outbox: list[Event] = field(default_factory=list)  # side-channel events (mode changes, ...)
    extra_context: list[str] = field(default_factory=list)  # from session_start hooks
    turn_starts: dict[int, int] = field(default_factory=dict)  # checkpoint turn -> message index
    sink: Any = None  # callable(Event) while a turn is streaming

    # -- transcript ------------------------------------------------------- #

    @property
    def transcript_path(self) -> Path:
        return self.directory / "transcript.jsonl"

    def append(self, message: Message) -> None:
        self.messages.append(message)
        try:
            with self.transcript_path.open("a", encoding="utf-8") as handle:
                handle.write(
                    json.dumps({"role": message.role, "content": message.content}, default=str)
                    + "\n"
                )
        except OSError as exc:
            # Disk full / permissions: keep working from memory, tell the user once.
            if not self.services.get("transcript_warned"):
                self.services["transcript_warned"] = True
                self.emit("warning", message=f"could not save the transcript: {exc}")

    def replace_messages(self, messages: list[Message]) -> None:
        """After compaction or rewind: rewrite the transcript to match memory (atomically)."""
        self.messages = messages
        body = "".join(
            json.dumps({"role": m.role, "content": m.content}, default=str) + "\n" for m in messages
        )
        try:
            atomic_write(self.transcript_path, body.encode("utf-8"))
        except OSError as exc:
            self.emit("warning", message=f"could not rewrite the transcript: {exc}")

    def load_transcript(self) -> int:
        """Loads saved messages, skipping any line that is not valid (a crash mid-write).

        Returns the number of lines skipped.
        """
        skipped = 0
        if not self.transcript_path.is_file():
            return skipped
        for line in self.transcript_path.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                row = json.loads(line)
                if row["role"] not in ("user", "assistant") or not isinstance(row["content"], list):
                    raise ValueError("bad row")
            except (ValueError, KeyError, TypeError):
                skipped += 1
                continue
            self.messages.append(Message(row["role"], row["content"]))
        return skipped

    # -- small helpers ----------------------------------------------------- #

    def emit(self, kind: str, /, **data: Any) -> None:
        event = Event(kind, data)
        if self.sink is not None:
            self.sink(event)
        else:
            self.outbox.append(event)

    def drain_outbox(self) -> list[Event]:
        events, self.outbox = self.outbox, []
        return events

    def fire_hook(self, event: str, payload: dict[str, Any]) -> None:
        """Runs a hook event from synchronous code without waiting for it."""
        if not self.hooks.has(event):
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        task = loop.create_task(self.hooks.run(event, payload))
        self.services.setdefault("_hook_tasks", set()).add(task)
        task.add_done_callback(self.services["_hook_tasks"].discard)

    def set_mode(self, mode: str) -> None:
        before = self.permissions.mode
        if mode != before:
            self.previous_mode = before
        self.permissions.set_mode(mode)
        self.emit("mode_changed", mode=mode)
        if mode != before:
            self.fire_hook(
                "config_change", {"key": "permissions.mode", "before": before, "after": mode}
            )

    def switch_cwd(self, path: Path) -> None:
        before = str(self.cwd)
        self.cwd = Path(path).resolve()
        self.permissions.set_cwd(self.cwd)
        self.hooks.set_cwd(self.cwd)
        self.emit("cwd_changed", cwd=str(self.cwd))
        self.fire_hook(
            "cwd_changed", {"before": before, "after": str(self.cwd), "target": str(self.cwd)}
        )
