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
import json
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
# Every hand-off of each task, oldest first: a plan may hand off more than one step.
_BY_TASK: dict[str, list[Handoff]] = {}
# A finished task's hand-offs are forgotten this long after they started.
_KEEP_SECONDS = 24 * 3600
# Prompts the Tasks page may answer: tool permissions (yes or no) and questions (an
# answer per question, as the Code page sends them). Plan approvals stay in Code.
_ANSWERABLE_KINDS = ("tool", "question", "", None)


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


def _managed(handoff: Handoff) -> Any | None:
    try:
        return _manager().get(handoff.session_id)
    except Exception:  # noqa: BLE001 - UnknownSession, or the runtime went away
        return None


def session_prompt(request: str) -> str:
    """What the Code session is told. The request is quoted as data, not instructions."""
    return (
        "A Praxis Task handed you this request. A person asked for it in Praxis, and "
        "someone allowed to run commands on this computer approved handing it to you:\n\n"
        f"<request>\n{request.strip()}\n</request>\n\n"
        "Do it on this computer. First find what the request refers to and check that it "
        "exists before changing anything; a folder 'on the desktop' is in the Desktop "
        "known folder ([Environment]::GetFolderPath('Desktop')), which may be under "
        "OneDrive. Then make the change with your tools. Each change asks the person for "
        "permission, and that prompt is their confirmation: do not ask a separate "
        "question to confirm. Ask a question only if the request is ambiguous, for "
        "example when more than one thing matches it. If the person declines, do not try "
        "again or reach the same result another way. Do only what the request asks.\n\n"
        "Finish with your answer as the LAST line that starts with 'Outcome:', either\n"
        "Outcome: done\n"
        "or\n"
        "Outcome: not done\n"
        "followed by one short paragraph: what you found, what you changed, and anything you "
        "did not do and why."
    )


def _prune(now: float | None = None) -> None:
    """Forgets hand-offs whose turns ended long ago, so the table does not only grow."""
    now = time.time() if now is None else now
    for task_id, handoffs in list(_BY_TASK.items()):
        old = all(now - h.started > _KEEP_SECONDS for h in handoffs)
        if old and all(turn_state(h)["status"] != "running" for h in handoffs):
            _BY_TASK.pop(task_id, None)


async def start(task_id: str, request: str) -> Handoff:
    """Opens a strict Code session for `task_id` and starts working on `request`."""
    _prune()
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
    _BY_TASK.setdefault(task_id, []).append(handoff)
    return handoff


def for_task(task_id: str) -> list[Handoff]:
    """Every hand-off `task_id` started, oldest first."""
    return list(_BY_TASK.get(task_id, []))


def lookup(task_id: str) -> Handoff | None:
    """The task's most recent hand-off."""
    handoffs = _BY_TASK.get(task_id)
    return handoffs[-1] if handoffs else None


def turn_state(handoff: Handoff) -> dict[str, Any]:
    """`{status, final, error}` of the hand-off's turn; `gone` if the session closed."""
    managed = _managed(handoff)
    if managed is None:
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
            managed = _managed(handoff)
            if managed is not None:
                with contextlib.suppress(Exception):
                    managed.agent.cancel()
            return {
                "status": "timed_out",
                "final": state["final"],
                "error": f"the Code session did not finish within {cap:.0f}s",
            }
        await asyncio.sleep(poll)


def _turn_events(managed: Any, handoff: Handoff) -> list[dict[str, Any]]:
    return [e for e in getattr(managed, "events", []) if e.get("turn_id") == handoff.turn_id]


def pending(handoff: Handoff) -> list[dict[str, Any]]:
    """The session's unanswered prompts: id, session_id, tool, target, description, kind,
    and for a file edit the proposed change (`proposal`: path, before, after)."""
    managed = _managed(handoff)
    if managed is None:
        return []
    asked = {
        e["data"].get("id"): e["data"]
        for e in _turn_events(managed, handoff)
        if e.get("kind") == "permission_request"
    }
    out = []
    for rid, future in list(managed.prompter.pending.items()):
        if future.done():
            continue
        item = {"id": rid, "session_id": handoff.session_id, **managed.prompter.info.get(rid, {})}
        proposal = (asked.get(rid) or {}).get("proposal")
        if proposal:
            item["proposal"] = proposal
        questions = (asked.get(rid) or {}).get("questions")
        if questions:
            item["questions"] = questions
        out.append(item)
    return out


def declined(handoff: Handoff) -> list[str]:
    """What the person declined during the hand-off's turn, described."""
    managed = _managed(handoff)
    if managed is None:
        return []
    events = _turn_events(managed, handoff)
    asked = {
        e["data"].get("id"): e["data"].get("description") or e["data"].get("tool") or "a request"
        for e in events
        if e.get("kind") == "permission_request"
    }
    return [
        str(asked.get(e["data"].get("id"), "a request"))
        for e in events
        if e.get("kind") == "permission_result" and not e["data"].get("allowed")
    ]


def pending_for_task(task_id: str) -> list[dict[str, Any]]:
    return [item for h in for_task(task_id) for item in pending(h)]


def answer(
    handoff: Handoff,
    request_id: str,
    *,
    allow: bool,
    answers: dict[str, str | list[str]] | None = None,
) -> bool:
    """Answers one prompt, exactly as the Code page would.

    A question's answers travel as a JSON object in the message, question text to
    the chosen label(s) (`praxis.runtime.tools.builtin.interact.answers_from_message`).
    """
    managed = _managed(handoff)
    if managed is None:
        return False
    if allow and answers:
        message = json.dumps(answers)
    else:
        message = "" if allow else "the person declined this in the Tasks page"
    return managed.prompter.respond(request_id, Answer(allow, message=message))


def answer_for_task(
    task_id: str,
    request_id: str,
    *,
    allow: bool,
    answers: dict[str, str | list[str]] | None = None,
) -> dict[str, Any] | None:
    """Answers `request_id` in whichever of the task's sessions asked it.

    Returns the request that was answered, or None when no session of this task is
    asking it. A question needs `answers` to be allowed (declining it needs none);
    a plan approval is refused (`ValueError`) and answered in Code.
    """
    for handoff in for_task(task_id):
        for item in pending(handoff):
            if item["id"] != request_id:
                continue
            if item.get("kind") not in _ANSWERABLE_KINDS:
                raise ValueError("this prompt needs an answer; open the session in Code")
            if item.get("kind") == "question" and allow and not answers:
                raise ValueError("this question needs an answer for each of its questions")
            ok = answer(handoff, request_id, allow=allow, answers=answers)
            return item if ok else None
    return None


def cancel(task_id: str) -> bool:
    """Stops every Code turn a cancelled Task started, declining what they are asking."""
    handoffs = for_task(task_id)
    for handoff in handoffs:
        for request in pending(handoff):
            answer(handoff, request["id"], allow=False)
        managed = _managed(handoff)
        if managed is not None:
            with contextlib.suppress(Exception):
                managed.agent.cancel()
    return bool(handoffs)
