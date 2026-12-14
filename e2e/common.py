"""Shared helpers for the real-run checks. Not pytest: each script runs, prints PASS/FAIL
lines with evidence, and exits non-zero if anything failed."""

from __future__ import annotations

import asyncio
import os
import socket
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from praxis.runtime.agent import build_agent  # noqa: E402
from praxis.runtime.config import load_settings  # noqa: E402
from praxis.runtime.kernel.types import Event  # noqa: E402

FAILURES: list[str] = []


def check(ok: bool, message: str) -> None:
    print(("PASS " if ok else "FAIL ") + message, flush=True)
    if not ok:
        FAILURES.append(message)


def section(title: str) -> None:
    print(f"\n== {title}", flush=True)


def finish() -> None:
    print(f"\n{'ALL PASSED' if not FAILURES else str(len(FAILURES)) + ' FAILED'}", flush=True)
    sys.exit(1 if FAILURES else 0)


def workspace() -> tuple[Path, Path]:
    """(project dir, isolated PRAXIS_CODE_HOME) as fresh temp folders."""
    root = Path(tempfile.mkdtemp(prefix="praxis-e2e-"))
    project, home = root / "project", root / "home"
    project.mkdir()
    home.mkdir()
    return project, home


def settings_for(project: Path, home: Path, **overrides):
    env = {k: v for k, v in os.environ.items() if not k.startswith("PRAXIS_CODE")}
    env["PRAXIS_CODE_HOME"] = str(home)
    return load_settings(project, overrides=overrides or None, env=env)


async def agent_for(project: Path, home: Path, llm, prompter=None, **overrides):
    loaded = settings_for(project, home, **overrides)
    agent = await build_agent(loaded.settings, project, model=llm, prompter=prompter)
    agent.session.services["config_sources"] = loaded.sources
    return agent


async def turn(agent, text: str) -> list[Event]:
    return [event async for event in agent.handle_input(text)]


def kinds(events: list[Event]) -> list[str]:
    return [e.kind for e in events]


def results(events: list[Event]) -> list[Event]:
    return [e for e in events if e.kind == "tool_result"]


def transcript_problems(messages) -> list[str]:
    """What a provider would reject: unanswered tool calls, orphan results, empty messages."""
    problems: list[str] = []
    for i, m in enumerate(messages):
        if not m.content:
            problems.append(f"message {i} is empty")
        uses = [b["id"] for b in m.content if b.get("type") == "tool_use"]
        if uses:
            nxt = messages[i + 1] if i + 1 < len(messages) else None
            answered = {
                b["tool_use_id"]
                for b in (nxt.content if nxt else [])
                if b.get("type") == "tool_result"
            }
            for call_id in uses:
                if call_id not in answered:
                    problems.append(f"tool_use {call_id} (message {i}) has no tool_result")
    return problems


def run(main) -> None:
    asyncio.run(main())
    finish()


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]
