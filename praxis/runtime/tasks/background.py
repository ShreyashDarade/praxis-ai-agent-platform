"""Long-running shell commands that outlive a single tool call."""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import json
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from praxis.runtime.kernel.errors import ToolError
from praxis.runtime.kernel.shell import kill_tree, start_process

MAX_LOG_BYTES = 5_000_000


@dataclass
class BackgroundTask:
    id: str
    command: str
    description: str
    output_path: Path
    status: str = "running"  # running | completed | failed | stopped
    exit_code: int | None = None
    started: str = ""
    finished: str = ""
    process: asyncio.subprocess.Process | None = field(default=None, repr=False)
    pump: asyncio.Task | None = field(default=None, repr=False)


class TaskManager:
    def __init__(self, directory: Path, *, max_running: int = 8) -> None:
        self._dir = directory
        self._max = max_running
        self._tasks: dict[str, BackgroundTask] = {}
        self._ids = itertools.count(1)
        self._notifications: list[str] = []
        self._dir.mkdir(parents=True, exist_ok=True)
        self._index = self._dir / "tasks.json"
        self._history = self._load_history()  # tasks from earlier processes (read-only)

    def _load_history(self) -> list[dict]:
        try:
            rows = json.loads(self._index.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        for row in rows:
            if row.get("status") == "running":
                row["status"] = "orphaned"  # its process ended with the previous session
        return rows

    def _persist(self) -> None:
        rows = {r["id"]: r for r in self._history}
        for t in self._tasks.values():
            rows[t.id] = {
                "id": t.id,
                "command": t.command,
                "description": t.description,
                "status": t.status,
                "exit_code": t.exit_code,
                "log": str(t.output_path),
                "started": t.started,
                "finished": t.finished,
            }
        with contextlib.suppress(OSError):
            self._index.write_text(json.dumps(list(rows.values()), indent=1), encoding="utf-8")

    def history(self) -> list[dict]:
        self._persist()
        return json.loads(self._index.read_text(encoding="utf-8")) if self._index.exists() else []

    async def start_shell(
        self,
        command: str,
        *,
        cwd: Path,
        env: Mapping[str, str] | None = None,
        shell: str = "auto",
        description: str = "",
    ) -> BackgroundTask:
        if sum(t.status == "running" for t in self._tasks.values()) >= self._max:
            raise ToolError(f"too many background tasks running (limit {self._max})")
        task_id = f"t{next(self._ids)}"
        while any(r["id"] == task_id for r in self._history):  # ids stay unique across restarts
            task_id = f"t{next(self._ids)}"
        task = BackgroundTask(
            task_id,
            command,
            description,
            self._dir / f"{task_id}.log",
            started=time.strftime("%Y-%m-%dT%H:%M:%S"),
        )
        task.output_path.write_bytes(b"")
        task.process = await start_process(command, cwd=cwd, env=env, shell=shell)
        task.pump = asyncio.create_task(self._pump(task))
        self._tasks[task_id] = task
        self._persist()
        self._notify("task_created", {"name": task_id, "task_id": task_id, "command": command})
        return task

    def _notify(self, event: str, payload: dict) -> None:
        listener = getattr(self, "listener", None)
        if listener is not None:
            with contextlib.suppress(Exception):  # a listener must never break a task
                listener(event, payload)

    async def _pump(self, task: BackgroundTask) -> None:
        assert task.process is not None and task.process.stdout is not None
        with task.output_path.open("ab") as sink:
            written = 0
            while chunk := await task.process.stdout.read(4096):
                if written < MAX_LOG_BYTES:  # keep draining so the process never blocks
                    sink.write(chunk[: MAX_LOG_BYTES - written])
                    sink.flush()
                    written += len(chunk)
                    if written >= MAX_LOG_BYTES:
                        sink.write(b"\n[log capped; further output discarded]\n")
        code = await task.process.wait()
        task.exit_code = code
        task.finished = time.strftime("%Y-%m-%dT%H:%M:%S")
        if task.status == "running":
            task.status = "completed" if code == 0 else "failed"
            self._notifications.append(
                f"background task {task.id} ({task.command[:60]}) {task.status}"
                f" with exit code {code}"
            )
        self._persist()
        self._notify(
            "task_completed",
            {"name": task.id, "task_id": task.id, "status": task.status, "exit_code": code},
        )

    def get(self, task_id: str) -> BackgroundTask | None:
        return self._tasks.get(task_id)

    def list(self) -> list[BackgroundTask]:
        return list(self._tasks.values())

    def tail(self, task_id: str, chars: int) -> str:
        task = self._tasks[task_id]
        data = task.output_path.read_bytes().decode("utf-8", errors="replace")
        return data[-chars:] if len(data) > chars else data

    async def stop(self, task_id: str) -> bool:
        task = self._tasks.get(task_id)
        if task is None or task.status != "running" or task.process is None:
            return False
        task.status = "stopped"
        kill_tree(task.process)
        if task.pump:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(task.pump, timeout=5)
        return True

    def notify(self, text: str) -> None:
        """Queues a notice for the model's next step (monitors, subagents, schedulers)."""
        self._notifications.append(text)
        del self._notifications[:-200]

    def drain_notifications(self) -> list[str]:
        """Completion messages since the last call; shown to the model once."""
        out, self._notifications = self._notifications, []
        return out

    async def shutdown(self) -> None:
        for task in list(self._tasks.values()):
            await self.stop(task.id)
