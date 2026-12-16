# praxis/skills/run_in_code_session.py
"""`run_in_code_session`: hands a request that needs this computer to a Code session.

Tasks reach data through connectors; they cannot touch the local computer. The Code
runtime (`praxis.runtime`) can - files and folders anywhere on the machine, programs, the
shell - and it asks the person before each change. This skill is the bridge: a Task step
that starts a Code session on the request, waits for it, and returns what it reports.

Two approvals stand between a request and a change:

1. This skill is `mutating`, so the Task pauses on the step until a person approves it,
   bound to the exact request text. The approver must also hold `code:execute`
   (`approver_permission`), the right the Code runtime itself requires: approving the
   step must not let an operator reach a shell they could not open directly.
2. The Code session runs with `praxis.runtime.server.handoff.STRICT_OVERRIDES`, so every
   edit, command and network call asks the person again, whatever the saved settings say.

Only registered where the Code runtime is mounted (`PRAXIS_CODE_API_ENABLED` and
`PRAXIS_AUTH_ENABLED`, the conditions `praxis.api.main._mount_code_api` checks), read from
the raw environment like the web tools, so the planner is never offered a hand-off that
has nowhere to go.

The planner sees only a skill's name, risk and input/output descriptions, so the `request`
description is what tells it when to choose this skill.
"""

from __future__ import annotations

import os
import re
from typing import Any

from praxis.capabilities.registry import register_skill
from praxis.capabilities.skill import Skill, SkillConfigurationError

_TRUE = {"1", "true", "yes", "on"}
_OUTCOME = re.compile(r"^\s*outcome:\s*(not\s+done|done)\b", re.IGNORECASE | re.MULTILINE)
# The overall wait is this many Code permission timeouts: room for several prompts.
_WAIT_PERMISSION_TIMEOUTS = 6


def code_runtime_enabled() -> bool:
    """True where `_mount_code_api` mounts the Code runtime (it needs auth too)."""
    flag = os.environ.get("PRAXIS_CODE_API_ENABLED", "").strip().lower()
    auth = os.environ.get("PRAXIS_AUTH_ENABLED", "").strip().lower()
    return flag in _TRUE and auth in _TRUE


class RunInCodeSessionSkill(Skill):
    name = "run_in_code_session"
    risk = "mutating"
    approver_permission = "code:execute"
    inputs = {
        "request": (
            "the person's request, in their own words with every name and path they gave, "
            "for anything that needs THIS computer itself: files or folders anywhere on it "
            "(the Desktop, Documents, Downloads, ...), creating, moving, renaming or "
            "deleting them, installed programs, or shell commands. A Code session on this "
            "computer does it and asks the person before each change. Use this instead of "
            "cannot_fulfil for local computer work"
        ),
    }
    outputs = {
        "session_id": "the Code session that did the work (open it in Code to see every step)",
        "status": "'done' when the session reports the request done",
        "outcome": "the Code session's own report: what it found and what it changed",
    }

    async def run(self, **kwargs: Any) -> Any:
        from praxis.runtime.server import handoff

        request = str(kwargs.get("request") or "").strip()
        if not request:
            raise ValueError("run_in_code_session needs a request")
        manager = handoff.get_manager()
        if manager is None:
            raise SkillConfigurationError(
                "the Code runtime is not running in this Praxis, so local work cannot be "
                "handed off (it runs in the desktop app, or where PRAXIS_CODE_API_ENABLED "
                "and PRAXIS_AUTH_ENABLED are set)"
            )
        task_id = str(kwargs.get("task_id") or "")
        timeout = getattr(
            getattr(getattr(manager, "settings", None), "server", None),
            "permission_timeout_seconds",
            300,
        )
        started = await handoff.start(task_id, request)
        state = await handoff.wait(started, cap=float(timeout) * _WAIT_PERMISSION_TIMEOUTS)

        final = str(state.get("final") or "").strip()
        if state["status"] != "completed":
            reason = state.get("error") or state["status"]
            raise RuntimeError(
                f"the Code session {started.session_id} did not finish: {reason}"
                + (f". Its last words: {final}" if final else "")
            )
        verdict = _OUTCOME.search(final)
        if verdict is None or verdict.group(1).lower() != "done":
            raise RuntimeError(
                f"the Code session {started.session_id} did not do it: "
                + (final or "it ended without a report")
            )
        return {"session_id": started.session_id, "status": "done", "outcome": final}


if code_runtime_enabled():
    register_skill(RunInCodeSessionSkill())
