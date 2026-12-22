"""Runs user-defined hooks around the agent's lifecycle.

Four kinds of hook (`type`):

  command  a shell line (or shell-free `args`) that receives the event as JSON on stdin.
           exit 0  continue; stdout, if JSON, may carry {"decision": "block"|"allow"|"deny",
                   "reason": "..."} or {"additionalContext": "..."}; other stdout becomes
                   context for session_start and user_prompt_submit.
           exit 2  BLOCK; stderr is the reason, shown to the model.
           other   a non-blocking error: reported, the run continues.
  prompt   one model call judges the event (the `prompt`, with $ARGUMENTS = event JSON)
           and answers with the same JSON.
  agent    a read-only subagent investigates the event, then answers with the same JSON.
  http     the event JSON is POSTed to `url` (it must match `allowed_http_urls`); the JSON
           reply is applied.

`matcher` filters tool, permission and subagent events by name; `when` filters by target;
`if` is a permission rule (`bash(git *)`) the call must match. `once` runs a hook at most
once per session; `async` runs it in the background, where it cannot block.

Plugins may also register in-process callables (see `HookRunner.register`).
"""

from __future__ import annotations

import asyncio
import fnmatch
import json
import os
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from praxis.runtime.config.schema import HOOK_EVENTS, HookCommand, HooksSection
from praxis.runtime.kernel.shell import run_command

EVENTS = HOOK_EVENTS
TOOL_EVENTS = (
    "pre_tool_use",
    "post_tool_use",
    "post_tool_use_failure",
    "pre_file_edit",
    "post_file_edit",
    "pre_command",
    "post_command",
    "permission_request",
    "permission_denied",
)
NAMED_EVENTS = TOOL_EVENTS + ("subagent_start", "subagent_stop", "task_created", "task_completed")
CONTEXT_EVENTS = ("session_start", "user_prompt_submit", "setup", "instructions_loaded")

InProcessHook = Callable[[dict[str, Any]], Awaitable[dict[str, Any] | None]]
# (prompt, model name or None) -> the model's answer text
PromptEvaluator = Callable[[str, str | None], Awaitable[str]]
# (prompt) -> the subagent's final report
AgentEvaluator = Callable[[str], Awaitable[str]]

_VAR = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
HOOK_JUDGE_SYSTEM = (
    "You are a hook that reviews one event in a coding agent's session. Read the event and "
    "the instruction, then answer with ONLY a JSON object: "
    '{"decision": "allow" | "block", "reason": "<one sentence>"} and, if useful, '
    '"additionalContext": "<text for the agent>".'
)


@dataclass
class HookOutcome:
    blocked: bool = False
    reason: str = ""
    decision: str | None = None  # "allow" or "deny" from a permission_request hook
    context: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    statuses: list[str] = field(default_factory=list)


def _name_of(payload: dict[str, Any]) -> str:
    return str(payload.get("tool_name") or payload.get("name") or payload.get("agent") or "")


def parse_decision(text: str) -> dict[str, Any] | None:
    """The last JSON object in a model's answer, if any."""
    text = text.strip()
    end = text.rfind("}")
    while end >= 0:
        start = text.rfind("{", 0, end)
        while start >= 0:
            try:
                data = json.loads(text[start : end + 1])
                if isinstance(data, dict):
                    return data
            except json.JSONDecodeError:
                pass
            start = text.rfind("{", 0, start)
        end = text.rfind("}", 0, end)
    return None


class HookRunner:
    def __init__(self, config: HooksSection, *, cwd: Path, session_id: str, shell: str = "auto"):
        self._config = config
        self._cwd = cwd
        self._session_id = session_id
        self._shell = shell
        self._callables: dict[str, list[tuple[str, InProcessHook]]] = {e: [] for e in EVENTS}
        self._ran_once: set[int] = set()
        self._background: set[asyncio.Task] = set()
        self.prompt_evaluator: PromptEvaluator | None = None  # set by the agent
        self.agent_evaluator: AgentEvaluator | None = None
        self.rule_matcher: Callable[[str, str, dict], bool] | None = None  # (rule, tool, args)

    def set_cwd(self, cwd: Path) -> None:
        self._cwd = cwd

    def configured(self) -> dict[str, list[dict]]:
        """Configured hooks per event (events without hooks are left out)."""
        out: dict[str, list[dict]] = {}
        for event in EVENTS:
            rows = [
                h.model_dump(by_alias=True, exclude_defaults=True) for h in self.commands(event)
            ]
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
        return list(getattr(self._config, event, [])) if self._config.enabled else []

    def has(self, event: str) -> bool:
        return bool(self.commands(event) or self._callables.get(event))

    async def run(self, event: str, payload: dict[str, Any] | None = None) -> HookOutcome:
        payload = {
            "event": event,
            "session_id": self._session_id,
            "cwd": str(self._cwd),
            **(payload or {}),
        }
        name = _name_of(payload)
        outcome = HookOutcome()
        if not self._config.enabled:
            return outcome

        target = str(payload.get("target", ""))
        hooks = sorted(self.commands(event), key=lambda h: h.priority)  # stable: ties keep order
        for hook in hooks:
            if event in NAMED_EVENTS and not fnmatch.fnmatchcase(name, hook.matcher):
                continue
            if hook.when and not fnmatch.fnmatchcase(target.replace("\\", "/"), hook.when):
                continue
            if hook.if_rule and not self._rule_applies(hook.if_rule, payload):
                continue
            if hook.once:
                if id(hook) in self._ran_once:
                    continue
                self._ran_once.add(id(hook))
            if hook.status_message:
                outcome.statuses.append(hook.status_message)
            if hook.run_async:
                task = asyncio.create_task(self._dispatch(hook, event, payload, HookOutcome()))
                self._background.add(task)
                task.add_done_callback(self._background.discard)
                continue
            await self._dispatch(hook, event, payload, outcome)
            if outcome.blocked:
                return outcome

        for matcher, fn in self._callables.get(event, []):
            if event in NAMED_EVENTS and not fnmatch.fnmatchcase(name, matcher):
                continue
            result = await fn(payload) or {}
            self._apply_json(result, event, outcome)
            if outcome.blocked:
                return outcome
        return outcome

    async def drain(self, timeout: float = 5.0) -> None:
        """Waits for async hooks still running (session end)."""
        if self._background:
            await asyncio.wait(list(self._background), timeout=timeout)

    # -- internals -------------------------------------------------------- #

    def _rule_applies(self, rule: str, payload: dict[str, Any]) -> bool:
        if self.rule_matcher is None:
            return True
        return self.rule_matcher(rule, _name_of(payload), payload.get("tool_input") or {})

    async def _dispatch(
        self, hook: HookCommand, event: str, payload: dict[str, Any], outcome: HookOutcome
    ) -> None:
        try:
            if hook.type == "command":
                await self._run_command(hook, event, payload, outcome)
            elif hook.type == "prompt":
                await self._run_prompt(hook, event, payload, outcome)
            elif hook.type == "agent":
                await self._run_agent(hook, event, payload, outcome)
            else:
                await self._run_http(hook, event, payload, outcome)
        except TimeoutError:
            self._fail(hook, f"{hook.type} hook timed out after {hook.timeout_seconds}s", outcome)
        except Exception as exc:  # noqa: BLE001 - a broken hook follows on_failure
            self._fail(hook, f"{hook.type} hook failed: {exc}", outcome)

    def _fail(self, hook: HookCommand, failure: str, outcome: HookOutcome) -> None:
        if hook.on_failure == "block":
            outcome.blocked = True
            outcome.reason = f"{failure} (on_failure = block)"
        elif hook.on_failure == "warn":
            outcome.warnings.append(failure)

    async def _run_command(
        self, hook: HookCommand, event: str, payload: dict[str, Any], outcome: HookOutcome
    ) -> None:
        stdin = json.dumps(payload, default=str).encode("utf-8")
        if hook.args:
            result = await _exec_args(hook.args, self._cwd, stdin, hook.timeout_seconds)
        elif hook.command:
            result = await run_command(
                hook.command,
                cwd=self._cwd,
                shell=self._shell,
                timeout=hook.timeout_seconds,
                stdin_data=stdin,
            )
        else:
            self._fail(hook, "command hook has neither command nor args", outcome)
            return
        label = hook.command or " ".join(hook.args)
        failure = None
        if result.timed_out:
            failure = f"hook timed out after {hook.timeout_seconds}s: {label}"
        elif result.exit_code == 2:
            outcome.blocked = True
            outcome.reason = result.output.strip() or f"blocked by hook: {label}"
        elif result.exit_code != 0:
            failure = f"hook exited {result.exit_code}: {label}"
        if failure:
            self._fail(hook, failure, outcome)
        elif result.exit_code == 0:
            self._apply_text(result.output, event, outcome)

    async def _run_prompt(
        self, hook: HookCommand, event: str, payload: dict[str, Any], outcome: HookOutcome
    ) -> None:
        if self.prompt_evaluator is None:
            self._fail(hook, "prompt hooks need a model; none is available", outcome)
            return
        event_json = json.dumps(payload, default=str, indent=2)[:20_000]
        instruction = (hook.prompt or "Should this be allowed?").replace("$ARGUMENTS", event_json)
        text = await asyncio.wait_for(
            self.prompt_evaluator(f"{instruction}\n\nEvent:\n{event_json}", hook.model),
            timeout=hook.timeout_seconds,
        )
        self._apply_model_answer(hook, text, event, outcome)

    async def _run_agent(
        self, hook: HookCommand, event: str, payload: dict[str, Any], outcome: HookOutcome
    ) -> None:
        if self.agent_evaluator is None:
            self._fail(hook, "agent hooks need subagents; none are available", outcome)
            return
        event_json = json.dumps(payload, default=str, indent=2)[:20_000]
        instruction = (hook.prompt or "Check this event.").replace("$ARGUMENTS", event_json)
        brief = (
            f"{instruction}\n\nEvent:\n{event_json}\n\nInvestigate with read-only tools as "
            "needed. End your reply with ONLY a JSON object: "
            '{"decision": "allow" | "block", "reason": "..."}'
        )
        text = await asyncio.wait_for(
            self.agent_evaluator(brief), timeout=max(hook.timeout_seconds, 60)
        )
        self._apply_model_answer(hook, text, event, outcome)

    def _apply_model_answer(
        self, hook: HookCommand, text: str, event: str, outcome: HookOutcome
    ) -> None:
        data = parse_decision(text)
        if data is None:
            self._fail(hook, f"{hook.type} hook answered without a JSON decision", outcome)
            return
        self._apply_json(data, event, outcome)

    async def _run_http(
        self, hook: HookCommand, event: str, payload: dict[str, Any], outcome: HookOutcome
    ) -> None:
        import httpx

        url = hook.url or ""
        allowed = self._config.allowed_http_urls
        if not url or not any(fnmatch.fnmatchcase(url, pat) for pat in allowed):
            self._fail(hook, f"http hook URL is not in hooks.allowed_http_urls: {url}", outcome)
            return
        headers = {k: self._expand(v) for k, v in hook.headers.items()}
        async with httpx.AsyncClient(timeout=hook.timeout_seconds) as client:
            response = await client.post(url, json=payload, headers=headers)
        if response.status_code >= 400:
            self._fail(hook, f"http hook answered {response.status_code}: {url}", outcome)
            return
        self._apply_text(response.text, event, outcome)

    def _expand(self, value: str) -> str:
        allowed = set(self._config.allowed_env_vars)
        return _VAR.sub(
            lambda m: os.environ.get(m.group(1), "") if m.group(1) in allowed else m.group(0),
            value,
        )

    def _apply_text(self, raw: str, event: str, outcome: HookOutcome) -> None:
        text = raw.strip()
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
        decision = data.get("decision")
        if event == "permission_request" and decision in ("allow", "approve", "deny", "block"):
            outcome.decision = "allow" if decision in ("allow", "approve") else "deny"
            outcome.reason = str(data.get("reason") or "")
        elif decision in ("block", "deny"):
            outcome.blocked = True
            outcome.reason = str(data.get("reason") or "blocked by hook")
        if data.get("additionalContext"):
            outcome.context.append(str(data["additionalContext"]))


@dataclass
class _ExecResult:
    exit_code: int
    output: str
    timed_out: bool = False


async def _exec_args(args: list[str], cwd: Path, stdin: bytes, timeout: float) -> _ExecResult:
    """Runs a hook given as an argument list, with no shell in between."""
    proc = await asyncio.create_subprocess_exec(
        *args,
        cwd=str(cwd),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(stdin), timeout=timeout)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        return _ExecResult(-1, "", timed_out=True)
    code = proc.returncode or 0
    text = (err if code == 2 else out).decode("utf-8", errors="replace")
    return _ExecResult(code, text)

