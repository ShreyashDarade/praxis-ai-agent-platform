"""Hand-offs from the platform's Tasks to a Code session in the same process.

A Task step (`praxis.skills.run_in_code_session`) can delegate local work - files and
folders anywhere on the computer, programs, the shell - to a Code session. Two approvals
guard every change: the Task step itself, which the person approves in the Tasks page,
and then the Code session's own permission prompt for each edit, command or network call.

The second one cannot be skipped by configuration. A hand-off session is started with
`STRICT_OVERRIDES`: permission mode `default`, and ask rules on every category that
changes something. Ask rules come before allow rules, and the workspace-boundary check
already asks for any path outside the workspace, so neither the person's saved allow
rules nor an `auto`, `accept_edits` or `bypass` default lets a hand-off change something
unasked. `strict` closes the rest: MCP and plugin tools ask even when trusted as
read-only, and no `permission_request` hook may answer for the person. Subagents copy
the session's settings, so they inherit all of it. Deny rules still apply, and a person
answering "allow for this session" is their own choice.

The manager is the one `praxis.api.main._mount_code_api` mounts at /code, registered
here with `set_manager`; with no Code runtime mounted there is nothing to hand off to.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from praxis.runtime.permissions import Answer

if TYPE_CHECKING:  # pragma: no cover
    from praxis.runtime.server.manager import SessionManager

STRICT_OVERRIDES: dict[str, Any] = {
    "permissions": {"mode": "default", "ask": ["edit", "exec", "network"], "strict": True}
}

_MANAGER: SessionManager | None = None
_BY_TASK: dict[str, Handoff] = {}


class HandoffUnavailable(RuntimeError):
    """No Code runtime is mounted in this process."""


@dataclass(frozen=True)
class Handoff:
    task_id: str
    session_id: str
    turn_id: str
    started: float = field(default_factory=time.time, compare=False)


def set_manager(manager: SessionManager | None) -> None:
    global _MANAGER
    _MANAGER = manager


def get_manager() -> SessionManager | None:
    return _MANAGER


def _manager() -> SessionManager:
    if _MANAGER is None:
        raise HandoffUnavailable(
            "the Code runtime is not running in this Praxis (it runs in the desktop app, "
            "or where PRAXIS_CODE_API_ENABLED is set)"
        )
    return _MANAGER


def session_prompt(request: str) -> str:
    """What the Code session is told. The request is the person's, quoted as data."""
    return (
        "A Praxis Task handed you this request. The person who owns this computer asked "
        "for it and approved handing it to you:\n\n"
        f"<request>\n{request.strip()}\n</request>\n\n"
        "Do it on this computer. First find what the request refers to (a folder 'on the "
        "desktop' is in the person's Desktop folder, which may be under OneDrive) and "
        "check that it exists before changing anything. Make the change with your tools: "
        "each change asks the person for permission. If they decline, do not try again or "
        "reach the same result another way. Do only what the request asks.\n\n"
        "End with your answer in this form:\n"
        "Outcome: done   (or: Outcome: not done)\n"
        "then one short paragraph: what you found, what you changed, and anything you did "
        "not do and why."
    )


async def start(task_id: str, request: str) -> Handoff:
    """Opens a strict Code session for `task_id` and starts working on `request`."""
    manager = _manager()
    managed = await manager.create(None, "default", overrides=STRICT_OVERRIDES)
    session_id = managed.agent.session.id
    manager.tag(session_id, task_id=task_id, origin="task")
    # Listed in Code by the request, not by the first words of the wrapper prompt.
    with contextlib.suppress(Exception):
        from praxis.runtime.agent.commands.sessions import set_title, write_meta

        set_title(managed.agent.session, f"Task: {request}")
        write_meta(managed.agent.session, task_id=task_id)
    turn_id = managed.start_background(session_prompt(request))
    handoff = Handoff(task_id=task_id, session_id=session_id, turn_id=turn_id)
    _BY_TASK[task_id] = handoff
    return handoff


def lookup(task_id: str) -> Handoff | None:
    return _BY_TASK.get(task_id)


def turn_state(handoff: Handoff) -> dict[str, Any]:
    """`{status, final, error}` of the hand-off's turn; `gone` if the session closed."""
    try:
        managed = _manager().get(handoff.session_id)
    except Exception:  # noqa: BLE001 - UnknownSession, or the runtime went away
        return {"status": "gone", "final": "", "error": "the Code session is no longer open"}
    turn = managed.turns.get(handoff.turn_id) or {"status": "running", "final": "", "error": None}
    return {"status": turn["status"], "final": turn.get("final", ""), "error": turn.get("error")}


async def wait(handoff: Handoff, *, poll: float = 0.5, cap: float) -> dict[str, Any]:
    """Waits for the hand-off's turn to end, at most `cap` seconds (then cancels it)."""
    deadline = time.monotonic() + cap
    while True:
        state = turn_state(handoff)
        if state["status"] != "running":
            return state
        if time.monotonic() >= deadline:
            with contextlib.suppress(Exception):
                _manager().get(handoff.session_id).agent.cancel()
            return {
                "status": "timed_out",
                "final": state["final"],
                "error": f"the Code session did not finish within {cap:.0f}s",
            }
        await asyncio.sleep(poll)


def pending(handoff: Handoff) -> list[dict[str, Any]]:
    """The Code session's unanswered permission requests: id, tool, target, description."""
    try:
        prompter = _manager().get(handoff.session_id).prompter
    except Exception:  # noqa: BLE001 - session closed: nothing is pending
        return []
    return [
        {"id": rid, **prompter.info.get(rid, {})}
        for rid, future in list(prompter.pending.items())
        if not future.done()
    ]


def cancel(task_id: str) -> bool:
    """Stops the Code turn a cancelled Task started, and declines what it is asking."""
    started = _BY_TASK.get(task_id)
    if started is None:
        return False
    for request in pending(started):
        answer(started, request["id"], allow=False)
    with contextlib.suppress(Exception):
        _manager().get(started.session_id).agent.cancel()
    return True


def answer(handoff: Handoff, request_id: str, *, allow: bool) -> bool:
    """Answers one permission request, exactly as the Code page would."""
    try:
        prompter = _manager().get(handoff.session_id).prompter
    except Exception:  # noqa: BLE001
        return False
    message = "" if allow else "the person declined this in the Tasks page"
    return prompter.respond(request_id, Answer(allow, message=message))
