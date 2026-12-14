"""Background tasks and scheduling: /tasks, /loop, /cron, /jobs."""

from __future__ import annotations

import shlex

from praxis.runtime.agent.commands.router import CommandResult, command
from praxis.runtime.tasks import parse_when


@command("tasks", "background tasks: /tasks | output <id> | stop <id>")
async def tasks(agent, args):
    tm = agent.session.tasks
    verb, _, rest = args.partition(" ")
    rest = rest.strip()
    if verb == "output" and rest:
        task = tm.get(rest)
        if task is None:
            return CommandResult(f"no task {rest}")
        return CommandResult(f"[{task.status}]\n{tm.tail(rest, 4000)}")
    if verb == "stop" and rest:
        return CommandResult("stopped" if await tm.stop(rest) else "no such running task")
    rows = [f"{t.id}\t{t.status}\t{t.command[:70]}" for t in tm.list()]
    return CommandResult("\n".join(rows) or "no background tasks")


@command("loop", "repeat a prompt or command: /loop 5m <prompt> | list | stop <id>")
async def loop(agent, args):
    verb, _, rest = args.partition(" ")
    rest = rest.strip()
    if verb == "list" or not args:
        jobs = [
            j
            for j in (agent.session.scheduler.list() if agent.session.scheduler else [])
            if j.kind == "interval"
        ]
        return CommandResult(
            "\n".join(f"{j.id}\tevery {j.spec}\truns={j.runs}\t{j.action[:60]}" for j in jobs)
            or "no loops running"
        )
    if verb == "stop" and rest:
        sched = agent.session.scheduler
        return CommandResult("stopped" if sched and sched.remove(rest) else "no such loop")
    if not rest:
        return CommandResult("usage: /loop <interval> <prompt or /command>")
    try:
        job = agent.ensure_scheduler().add_interval(verb, rest)
    except Exception as exc:  # noqa: BLE001
        return CommandResult(str(exc))
    return CommandResult(f"looping every {job.spec} (id {job.id}); stop with /loop stop {job.id}")


@command("cron", 'cron jobs: /cron add "<m h dom mon dow>" <prompt> [--shell] | list | remove <id>')
async def cron(agent, args):
    verb, _, rest = args.partition(" ")
    rest = rest.strip()
    sched = agent.ensure_scheduler()
    if verb == "list" or not args:
        return CommandResult(
            "\n".join(
                f"{j.id}\t{j.spec}\t{j.action_type}\truns={j.runs}\t{j.action[:60]}"
                for j in sched.list()
                if j.kind == "cron"
            )
            or "no cron jobs"
        )
    if verb == "remove" and rest:
        return CommandResult("removed" if sched.remove(rest) else "no such job")
    if verb == "add" and rest:
        try:
            parts = shlex.split(rest)
        except ValueError as exc:
            return CommandResult(f"could not parse: {exc}")
        shell = "--shell" in parts
        parts = [p for p in parts if p != "--shell"]
        try:
            parts, retries = _flag(parts, "--retries")
        except ValueError as exc:
            return CommandResult(str(exc))
        if len(parts) < 2:
            return CommandResult('usage: /cron add "*/5 * * * *" <prompt> [--shell] [--retries N]')
        try:
            job = sched.add_cron(
                parts[0],
                " ".join(parts[1:]),
                action_type="shell" if shell else "prompt",
                retries=retries,
            )
        except Exception as exc:  # noqa: BLE001
            return CommandResult(str(exc))
        return CommandResult(
            f"scheduled {job.id}: {job.spec} ({job.action_type}); "
            "output is logged under <home>/jobs/"
        )
    return CommandResult("usage: /cron add|list|remove")


def _flag(parts: list[str], name: str, default: int = 0) -> tuple[list[str], int]:
    if name in parts:
        i = parts.index(name)
        try:
            value = int(parts[i + 1])
        except (IndexError, ValueError):
            raise ValueError(f"{name} needs a number") from None
        return parts[:i] + parts[i + 2 :], value
    return parts, default


@command(
    "schedule",
    "jobs: /schedule once <+5m|ISO> <prompt> [--shell] [--retries N] | list | history | remove",
)
async def schedule(agent, args):
    verb, _, rest = args.partition(" ")
    sched = agent.ensure_scheduler()
    try:
        if verb == "once":
            parts = shlex.split(rest)
            parts, retries = _flag(parts, "--retries")
            shell = "--shell" in parts
            parts = [p for p in parts if p != "--shell"]
            if len(parts) < 2:
                return CommandResult(
                    "usage: /schedule once <+5m|ISO time> <prompt> [--shell] [--retries N]"
                )
            job = sched.add_once(
                parse_when(parts[0]),
                " ".join(parts[1:]),
                action_type="shell" if shell else "prompt",
                retries=retries,
            )
            return CommandResult(f"scheduled {job.id} once at {job.run_at} (retries={retries})")
        if verb == "history":
            rows = [
                f"{r['finished_at']} {r['job_id']} {r['kind']} attempt {r['attempt']} "
                f"{r['status']} {r['error'][:80]}"
                for r in sched.history()
            ]
            return CommandResult("\n".join(rows) or "no runs yet")
        if verb == "remove":
            return CommandResult("removed" if sched.remove(rest.strip()) else "no such job")
        rows = [
            f"{j.id}\t{j.kind}\t{j.spec}\t{j.action_type}\truns={j.runs}\tretries={j.retries}"
            f"\t{j.last_error[:40]}\t{j.action[:50]}"
            for j in sched.list()
        ]
        return CommandResult("\n".join(rows) or "no scheduled jobs")
    except Exception as exc:  # noqa: BLE001 - ConfigError / ValueError
        return CommandResult(f"schedule: {exc}")
