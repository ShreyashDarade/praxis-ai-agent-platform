"""Runs user-defined hooks around the agent's lifecycle.

A hook is a shell command that receives the event as JSON on stdin.

  exit 0        continue. stdout, if JSON, may carry {"decision": "block",
                "reason": "..."} or {"additionalContext": "..."}; any other
                stdout becomes additional context for session_start and
                user_prompt_submit.
  exit 2        BLOCK. stderr is the reason, shown to the model.
  anything else non-blocking error: reported, the run continues.

Plugins may also register in-process callables (see `HookRunner.register`).
"""

from __future__ import annotations

import fnmatch
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from praxis.runtime.config.schema import HookCommand, HooksSection
from praxis.runtime.kernel.shell import run_command

EVENTS = (
    "session_start",
    "user_prompt_submit",
    "pre_tool_use",
    "post_tool_use",
    "pre_file_edit",
    "post_file_edit",
    "pre_command",
    "post_command",
    "pre_task",
    "post_task",
    "on_error",
    "stop",
    "pre_compact",
    "session_end",
)
TOOL_EVENTS = (
    "pre_tool_use",
    "post_tool_use",
    "pre_file_edit",
    "post_file_edit",
    "pre_command",
    "post_command",
)
CONTEXT_EVENTS = ("session_start", "user_prompt_submit")

InProcessHook = Callable[[dict[str, Any]], Awaitable[dict[str, Any] | None]]


@dataclass
class HookOutcome:
    blocked: bool = False
    reason: str = ""
    context: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


class HookRunner:
    def __init__(self, config: HooksSection, *, cwd: Path, session_id: str, shell: str = "auto"):
        self._config = config
        self._cwd = cwd
        self._session_id = session_id
        self._shell = shell
        self._callables: dict[str, list[tuple[str, InProcessHook]]] = {e: [] for e in EVENTS}

    def set_cwd(self, cwd: Path) -> None:
        self._cwd = cwd

    def configured(self) -> dict[str, list[dict]]:
        """Configured hook commands per event (events without hooks are left out)."""
        out: dict[str, list[dict]] = {}
        for event in EVENTS:
            rows = [h.model_dump() for h in getattr(self._config, event, [])]
            rows += [
                {"command": f"(in-process) {name}", "matcher": "*"}
                for name, _ in self._callables[event]
            ]
            if rows:
                out[event] = rows
        return out

    def register(self, event: str, hook: InProcessHook, matcher: str = "*") -> None:
        self._callables[event].append((matcher, hook))

    def commands(self, event: str) -> list[HookCommand]:
        return list(getattr(self._config, event)) if self._config.enabled else []

    async def run(self, event: str, payload: dict[str, Any] | None = None) -> HookOutcome:
        payload = {
            "event": event,
            "session_id": self._session_id,
            "cwd": str(self._cwd),
            **(payload or {}),
        }
        tool_name = payload.get("tool_name", "")
        outcome = HookOutcome()
        if not self._config.enabled:
            return outcome

        target = str(payload.get("target", ""))
        hooks = sorted(self.commands(event), key=lambda h: h.priority)  # stable: ties keep order
        for hook in hooks:
            if event in TOOL_EVENTS and not fnmatch.fnmatchcase(tool_name, hook.matcher):
                continue
            if hook.when and not fnmatch.fnmatchcase(target.replace("\\", "/"), hook.when):
                continue
            await self._run_command(hook, event, payload, outcome)
            if outcome.blocked:
                return outcome

        for matcher, fn in self._callables.get(event, []):
            if event in TOOL_EVENTS and not fnmatch.fnmatchcase(tool_name, matcher):
                continue
            result = await fn(payload) or {}
            self._apply_json(result, event, outcome)
            if outcome.blocked:
                return outcome
        return outcome

    # -- internals -------------------------------------------------------- #

    async def _run_command(
        self, hook: HookCommand, event: str, payload: dict[str, Any], outcome: HookOutcome
    ) -> None:
        result = await run_command(
            hook.command,
            cwd=self._cwd,
            shell=self._shell,
            timeout=hook.timeout_seconds,
            stdin_data=json.dumps(payload, default=str).encode("utf-8"),
        )
        failure = None
        if result.timed_out:
            failure = f"hook timed out after {hook.timeout_seconds}s: {hook.command}"
        elif result.exit_code == 2:
            outcome.blocked = True
            outcome.reason = result.output.strip() or f"blocked by hook: {hook.command}"
        elif result.exit_code != 0:
            failure = f"hook exited {result.exit_code}: {hook.command}"
        if failure:
            if hook.on_failure == "block":
                outcome.blocked = True
                outcome.reason = f"{failure} (on_failure = block)"
            elif hook.on_failure == "warn":
                outcome.warnings.append(failure)
        else:
            text = result.output.strip()
            if text.startswith("{"):
                try:
                    self._apply_json(json.loads(text), event, outcome)
                    return
                except json.JSONDecodeError:
                    pass
            if text and event in CONTEXT_EVENTS:
                outcome.context.append(text)

    @staticmethod
    def _apply_json(data: dict[str, Any], event: str, outcome: HookOutcome) -> None:
        if data.get("decision") in ("block", "deny"):
            outcome.blocked = True
            outcome.reason = str(data.get("reason") or "blocked by hook")
        if data.get("additionalContext"):
            outcome.context.append(str(data["additionalContext"]))
