"""Interval and cron jobs.

Cron expressions use APScheduler's `CronTrigger.from_crontab` (the same
dependency Praxis already uses for schedules), so time zones and DST are
handled by a library that has solved them rather than hand-rolled here.

Two lifetimes:
  * session jobs (`/loop`): live only as long as the process;
  * persistent jobs (`/cron`): saved to `<home>/schedules.json` and reloaded,
    so a long-running `praxis code serve` keeps firing them across restarts.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, field, fields
from datetime import UTC, datetime, timedelta
from pathlib import Path

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.date import DateTrigger
from apscheduler.triggers.interval import IntervalTrigger

from praxis.runtime.config.schema import SchedulerSection
from praxis.runtime.kernel.errors import ConfigError
from praxis.runtime.kernel.fs import atomic_write

_INTERVAL = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*(s|sec|m|min|h|d)?\s*$", re.IGNORECASE)
_UNITS = {"s": 1, "sec": 1, "m": 60, "min": 60, "h": 3600, "d": 86400, None: 1}


def parse_interval(text: str) -> float:
    """'30s', '5m', '2h', '1d' -> seconds. A bare number means seconds."""
    match = _INTERVAL.match(text)
    if not match:
        raise ConfigError(f"invalid interval {text!r} (try 30s, 5m, 2h)")
    unit = match.group(2).lower() if match.group(2) else None
    return float(match.group(1)) * _UNITS[unit]


@dataclass
class Job:
    id: str
    kind: str  # interval | cron
    spec: str  # "5m" or "*/5 * * * *"
    action: str  # prompt text or a shell command
    action_type: str = "prompt"  # prompt | shell
    persistent: bool = False
    runs: int = 0
    last_error: str = ""
    retries: int = 0  # extra attempts after a failure, with exponential backoff
    retry_delay_seconds: float = 5.0
    run_at: str = ""  # ISO time, for one-time jobs
    extra: dict = field(default_factory=dict)


JobRunner = Callable[[Job], Awaitable[None]]
FailureHandler = Callable[[Job, str], Awaitable[None]]


def parse_when(text: str, now: datetime | None = None) -> datetime:
    """'+5m', '+2h', '+30s' (relative) or an ISO time like '2026-12-31T09:00' (UTC if naive)."""
    now = now or datetime.now(UTC)
    text = text.strip()
    if text.startswith("+"):
        return now + timedelta(seconds=parse_interval(text[1:]))
    try:
        when = datetime.fromisoformat(text)
    except ValueError as exc:
        raise ConfigError(f"invalid time {text!r} (use +5m or an ISO time)") from exc
    return when if when.tzinfo else when.replace(tzinfo=UTC)


class Scheduler:
    def __init__(
        self,
        config: SchedulerSection,
        runner: JobRunner,
        store: Path | None = None,
        history: Path | None = None,
        on_failure: FailureHandler | None = None,
    ):
        self._config = config
        self._runner = runner
        self._store = store
        self._history = history or (store.parent / "jobs" / "history.jsonl" if store else None)
        self.on_failure = on_failure
        self._jobs: dict[str, Job] = {}
        try:
            self._aps = AsyncIOScheduler(timezone=config.timezone)
        except Exception as exc:  # noqa: BLE001 - tzlocal/pytz raise assorted types
            raise ConfigError(f"invalid scheduler.timezone {config.timezone!r}: {exc}") from exc
        self._started = False

    def start(self) -> None:
        if not self._started and self._config.enabled:
            self._aps.start()
            self._started = True
            self._load_persistent()

    def shutdown(self) -> None:
        if self._started:
            self._aps.shutdown(wait=False)
            self._started = False

    def add_interval(self, spec: str, action: str, *, action_type: str = "prompt") -> Job:
        seconds = parse_interval(spec)
        if seconds < self._config.min_interval_seconds:
            raise ConfigError(f"interval {seconds}s is below scheduler.min_interval_seconds")
        job = Job(uuid.uuid4().hex[:8], "interval", spec, action, action_type)
        self._schedule(job, IntervalTrigger(seconds=seconds, timezone=self._config.timezone))
        return job

    def add_cron(
        self,
        expression: str,
        action: str,
        *,
        action_type: str = "prompt",
        persistent: bool = True,
        retries: int = 0,
    ) -> Job:
        try:
            trigger = CronTrigger.from_crontab(expression, timezone=self._config.timezone)
        except ValueError as exc:
            raise ConfigError(f"invalid cron expression {expression!r}: {exc}") from exc
        job = Job(
            uuid.uuid4().hex[:8],
            "cron",
            expression,
            action,
            action_type,
            persistent,
            retries=retries,
        )
        self._schedule(job, trigger)
        if persistent:
            self._save()
        return job

    def add_once(
        self,
        when: datetime,
        action: str,
        *,
        action_type: str = "prompt",
        retries: int = 0,
        persistent: bool = True,
    ) -> Job:
        if when <= datetime.now(UTC):
            raise ConfigError("that time is in the past")
        job = Job(
            uuid.uuid4().hex[:8],
            "once",
            when.isoformat(),
            action,
            action_type,
            persistent,
            retries=retries,
            run_at=when.isoformat(),
        )
        self._schedule(job, DateTrigger(run_date=when))
        if persistent:
            self._save()
        return job

    def history(self, limit: int = 50) -> list[dict]:
        if not self._history or not self._history.is_file():
            return []
        rows = []
        for line in self._history.read_text(encoding="utf-8").splitlines()[-limit:]:
            with contextlib.suppress(ValueError):
                rows.append(json.loads(line))
        return rows

    def remove(self, job_id: str) -> bool:
        job = self._jobs.pop(job_id, None)
        if job is None:
            return False
        if self._started and self._aps.get_job(job_id):
            self._aps.remove_job(job_id)
        if job.persistent:
            self._save()
        return True

    def list(self) -> list[Job]:
        return list(self._jobs.values())

    # -- internals ---------------------------------------------------------- #

    def _schedule(self, job: Job, trigger) -> None:
        self._jobs[job.id] = job
        if self._started:
            self._aps.add_job(
                self._fire,
                trigger,
                args=[job.id],
                id=job.id,
                max_instances=1,
                coalesce=True,
                misfire_grace_time=30,
            )

    async def _fire(self, job_id: str) -> None:
        job = self._jobs.get(job_id)
        if job is None:
            return
        job.runs += 1
        for attempt in range(1, job.retries + 2):
            started = time.time()
            try:
                await self._runner(job)
                job.last_error = ""
                self._record(job, attempt, "succeeded", started)
                break
            except Exception as exc:  # noqa: BLE001 - a failing job must not kill the scheduler
                job.last_error = f"{type(exc).__name__}: {exc}"
                last = attempt > job.retries
                self._record(
                    job, attempt, "failed" if last else "retrying", started, job.last_error
                )
                if last:
                    if self.on_failure:
                        with contextlib.suppress(Exception):
                            await self.on_failure(job, job.last_error)
                    break
                await asyncio.sleep(job.retry_delay_seconds * (2 ** (attempt - 1)))
        if job.kind == "once":
            self._jobs.pop(job.id, None)
            if job.persistent:
                self._save()

    def _record(self, job: Job, attempt: int, status: str, started: float, error: str = "") -> None:
        if not self._history:
            return
        row = {
            "job_id": job.id,
            "kind": job.kind,
            "spec": job.spec,
            "action": job.action[:200],
            "attempt": attempt,
            "status": status,
            "error": error[:1000],
            "started_at": datetime.fromtimestamp(started, UTC).isoformat(timespec="seconds"),
            "finished_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "duration_seconds": round(time.time() - started, 3),
        }
        self._history.parent.mkdir(parents=True, exist_ok=True)
        with self._history.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(row) + "\n")

    def _save(self) -> None:
        if self._store is None:
            return
        rows = [{**asdict(j), "extra": {}} for j in self._jobs.values() if j.persistent]
        self._store.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(self._store, json.dumps(rows, indent=1).encode("utf-8"))

    def _load_persistent(self) -> None:
        """Reloads saved cron jobs. A damaged file or row is skipped, never fatal."""
        if self._store is None or not self._store.is_file():
            return
        try:
            rows = json.loads(self._store.read_text(encoding="utf-8"))
            if not isinstance(rows, list):
                raise ValueError("expected a list")
        except (OSError, ValueError):
            damaged = self._store.with_suffix(".json.corrupt")
            with contextlib.suppress(OSError):
                self._store.replace(damaged)  # keep it for inspection; start clean
            return
        known = {f.name for f in fields(Job)}
        for row in rows:
            try:
                job = Job(**{k: v for k, v in row.items() if k in known})
                job.extra = {}
                if job.kind == "once":
                    when = datetime.fromisoformat(job.run_at)
                    if when <= datetime.now(UTC):
                        self._record(
                            job, 0, "missed", time.time(), "the process was not running at its time"
                        )
                        continue
                    trigger = DateTrigger(run_date=when)
                else:
                    trigger = CronTrigger.from_crontab(job.spec, timezone=self._config.timezone)
            except (TypeError, ValueError):
                continue
            self._schedule(job, trigger)
