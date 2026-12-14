"""Runs a scheduled job with no human attached; output goes to a log file."""

from __future__ import annotations

import time
from pathlib import Path

from praxis.runtime.config.schema import Settings
from praxis.runtime.kernel.shell import run_command
from praxis.runtime.tasks.scheduler import Job


async def run_job_headless(settings: Settings, cwd: Path, job: Job) -> str:
    from praxis.runtime.agent.factory import build_agent
    from praxis.runtime.config import runtime_home

    home = runtime_home({"PRAXIS_CODE_HOME": settings.home} if settings.home else {})
    log = home / "jobs" / f"{job.id}.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    if job.action_type == "shell":
        result = await run_command(job.action, cwd=cwd, timeout=600)
        text = f"exit {result.exit_code}\n{result.output}"
    else:
        agent = await build_agent(settings, cwd)
        try:
            text = await agent.run_to_completion(job.action)
        finally:
            await agent.close()
    with log.open("a", encoding="utf-8") as handle:
        handle.write(f"[{stamp}] run {job.runs} ({job.kind} {job.spec})\n{text}\n\n")
    return text
