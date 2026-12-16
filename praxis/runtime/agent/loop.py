"""The agent loop: model <-> tools, wrapped in hooks, permissions and checkpoints.

Invariants this module maintains (each has a real-run check in `e2e/edge_cases.py`):

* The transcript is always valid to send to a provider: every `tool_use` is
  followed by a `tool_result`, even after a cancel, a crash or a resume.
* A turn never hangs on a person: unanswered permission asks are denied.
* Transient model failures are retried with backoff, but only before anything
  was streamed, and never for auth errors or an exhausted budget.
* Compaction can fail or be ineffective without aborting or thrashing the turn.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from praxis.runtime.agent.prompt import build_system_prompt
from praxis.runtime.agent.session import Session
from praxis.runtime.context import Compactor
from praxis.runtime.context.compaction import STRATEGIES, total_tokens
from praxis.runtime.kernel.fs import is_inside
from praxis.runtime.kernel.types import Event, Message, ToolOutput
from praxis.runtime.models.base import Completed, ModelClient, ModelRequest, TextDelta
from praxis.runtime.models.budget import BudgetExceeded
from praxis.runtime.permissions import PermissionRequest, Prompter, StaticPrompter
from praxis.runtime.tools.base import Category, ToolContext, validate_args
from praxis.runtime.tools.builtin.browser import close_browser

_END = object()
_TRANSIENT_STATUS = {408, 409, 425, 429, 500, 502, 503, 504, 529}
_TRANSIENT_NAMES = (
    "timeout",
    "connection",
    "ratelimit",
    "overloaded",
    "internalserver",
    "unavailable",
)
_OVERFLOW_HINTS = (
    "context length",
    "context_length",
    "maximum context",
    "too many tokens",
    "prompt is too long",
    "input is too long",
)


def is_transient(exc: BaseException) -> bool:
    """True for failures worth retrying: throttling, server errors, network drops."""
    if isinstance(exc, BudgetExceeded):
        return False
    status = getattr(exc, "status_code", None)
    if isinstance(status, int):
        return status in _TRANSIENT_STATUS
    name = type(exc).__name__.lower()
    return isinstance(exc, (TimeoutError, ConnectionError)) or any(
        n in name for n in _TRANSIENT_NAMES
    )


def is_context_overflow(exc: BaseException) -> bool:
    text = str(exc).lower()
    return any(hint in text for hint in _OVERFLOW_HINTS)


def result_content(output: ToolOutput) -> str | list[dict[str, Any]]:
    """A tool result's content: plain text, or text plus image blocks the model can see."""
    images = output.metadata.get("images") if output.metadata else None
    if not images:
        return output.text
    blocks: list[dict[str, Any]] = [{"type": "text", "text": output.text}]
    for img in images[:8]:
        blocks.append(
            {
                "type": "image",
                "source": {"type": "base64", "media_type": img["media_type"], "data": img["data"]},
            }
        )
    return blocks


class Agent:
    def __init__(self, session: Session, model: ModelClient, prompter: Prompter | None = None):
        self.session = session
        self.model = model
        policy = session.settings.permissions.non_interactive
        self.prompter: Prompter = prompter or StaticPrompter(
            policy == "allow", "no one is available to approve; configured to " + policy
        )
        self.compactor = Compactor(session.settings.context, model)
        self._cancelled = False
        self._started = False
        self._busy = asyncio.Lock()
        self._current: asyncio.Task | None = None
        # After a compaction that failed or did not help, wait for this many messages
        # before trying again, so a stuck window cannot re-bill a summary every step.
        self._compact_hold = 0
        session.services.update(
            tasks=session.tasks,
            skills=session.skills,
            worktrees=session.worktrees,
            switch_cwd=session.switch_cwd,
            plan_approval=self._plan_approval,
            get_mode=lambda: session.permissions.mode,
            ask_question=self._ask_question,
            spawn_subagent=self._spawn_subagent,
        )
        session.services.setdefault("subagents", [])
        from praxis.runtime.agent.subagents import SubagentManager
        from praxis.runtime.models.usage_ledger import UsageLedger

        self.usage_ledger = UsageLedger(session.home, session.settings)

        self.subagents = SubagentManager(self)
        session.services["subagent_manager"] = self.subagents
        session.services["stop_subagent"] = self.subagents.stop
        session.hooks.prompt_evaluator = self._hook_prompt
        session.hooks.agent_evaluator = self._hook_agent
        session.hooks.rule_matcher = self._hook_rule_matches
        session.tasks.listener = session.fire_hook
        session.services["fire_hook"] = session.fire_hook
        session.services["session_dir"] = str(session.directory)
        session.services["monitor_wake"] = self._monitor_wake
        session.services["emit"] = session.emit
        session.services["runtime_home"] = str(session.home)
        session.services["expand_skill_shell"] = self.expand_skill_shell
        from praxis.runtime.agent.commands import CommandRouter

        self.commands = CommandRouter(self)
        self._repair_transcript()  # a resumed transcript may end mid tool call

    # -- public API --------------------------------------------------------- #

    @property
    def busy(self) -> bool:
        return self._busy.locked()

    async def run(self, text: str) -> AsyncIterator[Event]:
        """Runs one user turn, yielding events as they happen."""
        async with self._busy:
            self._cancelled = False
            queue: asyncio.Queue = asyncio.Queue()
            self.session.sink = queue.put_nowait
            self._current = asyncio.create_task(self._guarded_turn(text, queue))
            try:
                while True:
                    event = await queue.get()
                    if event is _END:
                        break
                    yield event
                await self._current
            finally:
                if self._current and not self._current.done():
                    self._current.cancel()
                    with contextlib.suppress(asyncio.CancelledError, Exception):
                        await self._current
                self.session.sink = None
                self._current = None

    async def handle_input(self, line: str) -> AsyncIterator[Event]:
        """A user line: a slash command, or a prompt for the model."""
        line = line.strip()
        if not line:
            yield Event("warning", {"message": "empty input ignored"})
            return
        if line.startswith("/"):
            # Commands mutate session state, so never alongside a turn. Their events (e.g. a
            # permission request from a tool a command runs) stream to the caller exactly like
            # a turn's, so an HTTP or IDE client can answer them.
            async with self._busy:
                queue: asyncio.Queue = asyncio.Queue()
                self.session.sink = queue.put_nowait
                job = asyncio.create_task(self.commands.dispatch(line))
                try:
                    while not job.done() or not queue.empty():
                        getter = asyncio.create_task(queue.get())
                        done, _ = await asyncio.wait(
                            {job, getter}, return_when=asyncio.FIRST_COMPLETED
                        )
                        if getter in done:
                            yield getter.result()
                        else:
                            getter.cancel()
                    result = job.result()
                finally:
                    self.session.sink = None
                    if not job.done():
                        job.cancel()
            if result.output:
                yield Event("command_output", {"text": result.output})
            if result.exit:
                yield Event("exit", {})
            if result.prompt is None:
                return
            expansion = await self.session.hooks.run(
                "user_prompt_expansion", {"command": line, "prompt": result.prompt}
            )
            if expansion.blocked:
                yield Event("blocked", {"reason": expansion.reason})
                return
            line = result.prompt
        async for event in self.run(line):
            yield event

    async def run_to_completion(self, text: str) -> str:
        final = ""
        async for event in self.handle_input(text):
            if event.kind == "assistant_message" and event.data.get("text"):
                final = event.data["text"]
            elif event.kind == "error":
                final = final or f"error: {event.data.get('message', '')}"
        return final

    async def invoke_tool(
        self, name: str, args: dict[str, Any], *, approved: bool = False, interactive: bool = True
    ) -> ToolOutput:
        """Runs one tool through the SAME pipeline as a model call: validation, hooks,
        permissions, checkpoints. Slash commands and the SDK use this, so neither can
        bypass a deny rule or a hook. Callers must not hold a turn concurrently.

        approved:    the caller (a person) approves an `ask` decision; deny rules still apply.
        interactive: False for callers that cannot answer a prompt mid-call (a plain HTTP
                     request): an `ask` then fails fast with "approval required" instead of
                     waiting for an answer nobody can give.
        """
        events: list[Event] = []
        block = {
            "type": "tool_use",
            "id": f"cmd_{uuid.uuid4().hex[:8]}",
            "name": name,
            "input": args,
        }
        outer = self.session.sink  # a streaming caller (command over HTTP/IDE) sees the events

        def emit(event: Event) -> None:
            events.append(event)
            if outer is not None:
                outer(event)

        return await self._execute_tool(block, emit, pre_approved=approved, interactive=interactive)

    def record_error(self, source: str, message: str) -> None:
        errors = self.session.services.setdefault("errors", [])
        errors.append({"source": source, "message": message[:2000]})
        del errors[:-100]

    def cancel(self) -> None:
        self._cancelled = True
        if self._current and not self._current.done():
            self._current.cancel()

    async def compact_now(self, instructions: str = "") -> Event:
        await self.session.hooks.run("pre_compact", {"trigger": "manual"})
        result = await self._compact(instructions)
        await self.session.hooks.run(
            "post_compact",
            {"trigger": "manual", "before": result.before_tokens, "after": result.after_tokens},
        )
        return Event(
            "compacted",
            {
                "before": result.before_tokens,
                "after": result.after_tokens,
                "strategy": result.strategy,
                "compacted": result.compacted,
            },
        )

    async def close(self) -> None:
        s = self.session
        self.cancel()
        with contextlib.suppress(Exception):
            await s.hooks.run("session_end", {})
            await s.hooks.drain()
        with contextlib.suppress(Exception):
            await s.tasks.shutdown()
        with contextlib.suppress(Exception):
            await close_browser(s.services)
        with contextlib.suppress(Exception):
            await self.subagents.stop_all()
        if s.services.get("monitors") is not None:
            with contextlib.suppress(Exception):
                await s.services["monitors"].stop_all()
        for client in (s.services.get("lsp_clients") or {}).values():
            with contextlib.suppress(Exception):
                await client.close()
        if s.services.get("js_repl") is not None:
            with contextlib.suppress(Exception):
                await s.services["js_repl"].close()
        if s.services.get("mcp") is not None:
            with contextlib.suppress(Exception):
                await s.services["mcp"].close()
        with contextlib.suppress(Exception):
            from praxis.runtime.tools.builtin.kernel import shutdown_kernels

            await shutdown_kernels(s.services)
        if s.scheduler:
            s.scheduler.shutdown()

    # -- scheduled jobs --------------------------------------------------------- #

    def ensure_scheduler(self):
        from praxis.runtime.tasks import Scheduler

        s = self.session
        if s.scheduler is None:
            s.scheduler = Scheduler(
                s.settings.scheduler,
                self._run_job,
                store=s.home / "schedules.json",
                on_failure=self._job_failed,
            )
            s.scheduler.start()
        return s.scheduler

    async def _run_job(self, job) -> None:
        """`/loop` jobs feed this session; `/cron` jobs run in a fresh headless agent."""
        if job.kind == "interval" and job.action_type == "prompt":
            # Coalesce: if this job's previous prompt has not been picked up (the session
            # is busy or the user is typing), skip rather than build an unbounded backlog.
            if job.extra.get("queued"):
                return
            job.extra["queued"] = True
            await self.session.inbox.put((job.id, job.action))
            return
        from praxis.runtime.agent.jobs import run_job_headless

        await run_job_headless(self.session.settings, self.session.cwd, job)

    async def _job_failed(self, job, error: str) -> None:
        self.record_error(f"job:{job.id}", error)
        await self.session.hooks.run(
            "on_error", {"source": "job", "job_id": job.id, "spec": job.spec, "error": error}
        )

    def mark_inbox_consumed(self, job_id: str) -> None:
        if self.session.scheduler:
            for job in self.session.scheduler.list():
                if job.id == job_id:
                    job.extra["queued"] = False

    # -- transcript integrity --------------------------------------------------- #

    def _repair_transcript(self) -> int:
        """Gives every dangling tool_use an error result so the transcript stays valid.

        Providers reject a request where an assistant `tool_use` is not answered by a
        `tool_result`. That state arises when a turn is cancelled or a process dies
        between the model's reply and the tool results.
        """
        s = self.session
        if not s.messages:
            return 0
        answered: set[str] = set()
        last_use_index = None
        for index, message in enumerate(s.messages):
            for block in message.content:
                if block.get("type") == "tool_result":
                    answered.add(block["tool_use_id"])
            if message.role == "assistant" and message.tool_uses():
                last_use_index = index
        if last_use_index is None:
            return 0
        missing = [b for b in s.messages[last_use_index].tool_uses() if b["id"] not in answered]
        if not missing:
            return 0
        results = [
            {
                "type": "tool_result",
                "tool_use_id": b["id"],
                "content": "interrupted before this tool finished",
                "is_error": True,
            }
            for b in missing
        ]
        following = s.messages[last_use_index + 1 :]
        if following and following[0].role == "user":
            # Results belong in the user message right after the tool_use.
            next_message = following[0]
            have = {
                b["tool_use_id"] for b in next_message.content if b.get("type") == "tool_result"
            }
            next_message.content[:0] = [r for r in results if r["tool_use_id"] not in have]
            s.replace_messages(s.messages)
        else:
            s.append(Message("user", results))
        return len(missing)

    @staticmethod
    def _normalize_blocks(blocks: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Fills missing tool ids and makes duplicates unique (providers reject both)."""
        seen: set[str] = set()
        out = []
        for block in blocks:
            if block.get("type") == "tool_use":
                call_id = block.get("id") or f"call_{uuid.uuid4().hex[:12]}"
                while call_id in seen:
                    call_id = f"{call_id}_{uuid.uuid4().hex[:4]}"
                seen.add(call_id)
                block = {**block, "id": call_id}
            out.append(block)
        return out

    # -- the turn -------------------------------------------------------------- #

    async def _guarded_turn(self, text: str, queue: asyncio.Queue) -> None:
        emit = queue.put_nowait
        try:
            await self._turn(text, emit)
        except asyncio.CancelledError:
            emit(Event("cancelled", {}))
        except BudgetExceeded as exc:
            emit(Event("error", {"type": "BudgetExceeded", "message": str(exc)}))
        except Exception as exc:  # noqa: BLE001 - surfaced to the client, never swallowed
            emit(Event("error", {"type": type(exc).__name__, "message": str(exc)}))
            self.record_error("turn", f"{type(exc).__name__}: {exc}")
            with contextlib.suppress(Exception):
                await self.session.hooks.run(
                    "on_error", {"source": "turn", "error": f"{type(exc).__name__}: {exc}"}
                )
                await self.session.hooks.run("post_task", {"kind": "user", "status": "failed"})
                await self.session.hooks.run(
                    "stop_failure", {"error": f"{type(exc).__name__}: {exc}"}
                )
        finally:
            # Whatever happened, leave a transcript a provider will accept next time.
            with contextlib.suppress(Exception):
                self._repair_transcript()
            emit(_END)

    async def _turn(self, text: str, emit) -> None:
        s = self.session
        if not self._started:
            self._started = True
            outcome = await s.hooks.run("session_start", {})
            s.extra_context.extend(outcome.context)
            loaded = await s.hooks.run(
                "instructions_loaded",
                {"files": [str(f) for f in s.memory.files], "chars": len(s.memory.text)},
            )
            s.extra_context.extend(loaded.context)
        await self._report_changed_files()
        outcome = await s.hooks.run("user_prompt_submit", {"prompt": text})
        for warning in outcome.warnings:
            emit(Event("warning", {"message": warning}))
        if outcome.blocked:
            emit(Event("blocked", {"reason": outcome.reason}))
            return
        window = s.settings.context.window_tokens
        if len(text) // 4 > window:
            emit(
                Event(
                    "error",
                    {
                        "type": "PromptTooLarge",
                        "message": f"the prompt is about {len(text) // 4:,} tokens, "
                        f"over the {window:,} token window",
                    },
                )
            )
            return
        if s.settings.checkpoints.enabled:
            turn = s.checkpoints.begin_turn(text[:80])
            s.turn_starts[turn] = len(s.messages)

        blocks: list[dict[str, Any]] = [{"type": "text", "text": text}]
        blocks += [
            {"type": "text", "text": f"<hook_context>{c}</hook_context>"} for c in outcome.context
        ]
        s.append(Message("user", blocks))
        pre_task = await s.hooks.run("pre_task", {"kind": "user", "prompt": text})
        if pre_task.blocked:
            emit(Event("blocked", {"reason": pre_task.reason}))
            s.append(
                Message.assistant(
                    [{"type": "text", "text": f"(blocked by a hook: {pre_task.reason})"}]
                )
            )
            return

        stop_continuations = 0
        for _ in range(s.settings.agent.max_iterations):
            self._inject_notifications()
            await self._maybe_compact(emit)
            completed = await self._call_model_resilient(emit)
            blocks_out = self._normalize_blocks(completed.blocks)
            text_out = "".join(b.get("text", "") for b in blocks_out if b["type"] == "text")
            if not blocks_out:
                # An empty assistant message is invalid to send back; record a placeholder.
                blocks_out = [{"type": "text", "text": "(the model returned no content)"}]
                emit(Event("warning", {"message": "the model returned an empty response"}))
            s.append(Message.assistant(blocks_out))
            emit(
                Event("assistant_message", {"text": text_out, "stop_reason": completed.stop_reason})
            )
            if text_out and s.hooks.has("message_display"):
                await s.hooks.run("message_display", {"text": text_out})

            uses = [b for b in blocks_out if b["type"] == "tool_use"]
            if not uses:
                if completed.stop_reason == "max_tokens":
                    emit(Event("warning", {"message": "the reply was cut off at the token limit"}))
                stop = await s.hooks.run("stop", {"last_message": text_out})
                if stop.blocked and stop_continuations < 2:
                    stop_continuations += 1
                    s.append(Message.user(f"A stop hook asked you to continue: {stop.reason}"))
                    continue
                break

            results: list[dict[str, Any]] = []
            try:
                for block in uses:
                    if self._cancelled:
                        output = ToolOutput("cancelled by the user", is_error=True)
                    else:
                        output = await self._execute_tool(block, emit)
                    results.append(
                        {
                            "type": "tool_result",
                            "tool_use_id": block["id"],
                            "content": result_content(output),
                            "is_error": output.is_error,
                        }
                    )
            finally:
                # Even on cancellation: answer every call so the transcript stays valid.
                answered = {r["tool_use_id"] for r in results}
                results += [
                    {
                        "type": "tool_result",
                        "tool_use_id": b["id"],
                        "is_error": True,
                        "content": "cancelled before this tool ran",
                    }
                    for b in uses
                    if b["id"] not in answered
                ]
                s.append(Message("user", results))
            if s.hooks.has("post_tool_batch"):
                await s.hooks.run(
                    "post_tool_batch",
                    {
                        "tools": [
                            {"tool_name": b["name"], "tool_input": b.get("input", {})} for b in uses
                        ],
                        "errors": sum(1 for r in results if r.get("is_error")),
                    },
                )
            if self._cancelled:
                break
        else:
            emit(
                Event(
                    "error",
                    {
                        "type": "MaxIterations",
                        "message": f"stopped after {s.settings.agent.max_iterations} steps",
                    },
                )
            )
        await s.hooks.run(
            "post_task", {"kind": "user", "status": "cancelled" if self._cancelled else "completed"}
        )
        emit(
            Event(
                "turn_end",
                {
                    "input_tokens": s.usage.input_tokens,
                    "output_tokens": s.usage.output_tokens,
                    "mode": s.permissions.mode,
                },
            )
        )

    # -- the model call ------------------------------------------------------------ #

    async def _call_model_resilient(self, emit) -> Completed:
        """Retries transient failures; compacts and retries once on context overflow."""
        cfg = self.session.settings.model
        overflow_retried = False
        attempt = 0
        while True:
            streamed = False
            try:
                return await self._call_model(emit)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - classified below
                streamed = getattr(exc, "_praxis_streamed", False)
                if is_context_overflow(exc) and not overflow_retried:
                    overflow_retried = True
                    emit(Event("warning", {"message": "context window exceeded; compacting"}))
                    result = await self._compact()
                    if result.compacted:
                        self.session.replace_messages(result.messages)
                        continue
                if is_transient(exc) and not streamed and attempt < cfg.max_retries:
                    delay = cfg.retry_base_seconds * (2**attempt)
                    attempt += 1
                    emit(
                        Event(
                            "warning",
                            {
                                "message": f"model call failed ({type(exc).__name__}); "
                                f"retry {attempt}/{cfg.max_retries} in {delay:.1f}s"
                            },
                        )
                    )
                    await asyncio.sleep(delay)
                    continue
                raise

    async def _call_model(self, emit) -> Completed:
        s = self.session
        self.usage_ledger.settings = s.settings
        self.usage_ledger.check()
        request = ModelRequest(
            system=build_system_prompt(s),
            messages=list(s.messages),
            tools=self._active_specs(),
            max_tokens=s.settings.model.max_tokens,
        )
        completed: Completed | None = None
        streamed = False
        try:
            async for event in self.model.stream(request):
                if isinstance(event, TextDelta):
                    streamed = True
                    emit(Event("text_delta", {"text": event.text}))
                elif isinstance(event, Completed):
                    completed = event
        except Exception as exc:
            exc._praxis_streamed = streamed  # type: ignore[attr-defined]
            raise
        if completed is None:
            raise RuntimeError("the model stream ended without a response")
        s.usage.add(completed.usage)
        self.usage_ledger.record(
            s.id, s.settings.model.name, completed.usage.input_tokens, completed.usage.output_tokens
        )
        s.last_input_tokens = completed.usage.input_tokens
        emit(
            Event(
                "usage",
                {
                    "input_tokens": completed.usage.input_tokens,
                    "output_tokens": completed.usage.output_tokens,
                },
            )
        )
        return completed

    def _inject_notifications(self) -> None:
        notes = self.session.tasks.drain_notifications()
        if notes and self.session.messages and self.session.messages[-1].role == "user":
            self.session.messages[-1].content.append(
                {"type": "text", "text": "<system_notice>" + "; ".join(notes) + "</system_notice>"}
            )

    # -- compaction ------------------------------------------------------------------ #

    async def _compact(self, instructions: str = ""):
        """Compacts with the configured strategy; falls back to pruning if it fails."""
        s = self.session
        try:
            result = await self.compactor.compact(s.messages, instructions)
            self._remember_summary(result)
            return result
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - e.g. the summary call failed or the budget is spent
            fallback = STRATEGIES.find("prune_tool_results")
            if fallback is None:
                raise
            from praxis.runtime.context.compaction import CompactionResult

            before = total_tokens(s.messages)
            messages = await fallback(s.messages, s.settings.context, None, instructions)
            return CompactionResult(
                messages,
                before,
                total_tokens(messages),
                "prune_tool_results (fallback)",
                compacted=messages is not s.messages,
            )

    def _remember_summary(self, result) -> None:
        """Keeps the compaction summary in the persistent scratchpad (session continuity)."""
        s = self.session
        if not (result.compacted and s.scratchpad and s.settings.scratchpad.auto_update):
            return
        head = result.messages[0].text() if result.messages else ""
        if head.startswith("<conversation_summary>"):
            summary = head.removeprefix("<conversation_summary>").removesuffix(
                "</conversation_summary>"
            )
            with contextlib.suppress(Exception):
                s.scratchpad.record("Session summaries", " ".join(summary.split())[:1900])

    async def _maybe_compact(self, emit) -> None:
        s = self.session
        if len(s.messages) < self._compact_hold:
            return
        if not self.compactor.should_compact(s.messages, s.last_input_tokens):
            return
        await s.hooks.run("pre_compact", {"trigger": "auto"})
        result = await self._compact()
        if result.compacted:
            s.replace_messages(result.messages)
            s.last_input_tokens = 0
            await s.hooks.run(
                "post_compact",
                {"trigger": "auto", "before": result.before_tokens, "after": result.after_tokens},
            )
            emit(
                Event(
                    "compacted",
                    {
                        "before": result.before_tokens,
                        "after": result.after_tokens,
                        "strategy": result.strategy,
                        "compacted": True,
                    },
                )
            )
        still_over = self.compactor.should_compact(s.messages, 0)
        if not result.compacted or still_over:
            # Could not shrink below the threshold (or nothing was cuttable): do not retry
            # every step. Wait for the conversation to grow before trying again.
            self._compact_hold = len(s.messages) + 6
            if still_over:
                emit(
                    Event(
                        "warning",
                        {
                            "message": "context is still large after compaction; "
                            "consider /clear or a narrower task"
                        },
                    )
                )

    # -- one tool call ------------------------------------------------------------ #

    def _context(self) -> ToolContext:
        s = self.session
        return ToolContext(
            cwd=s.cwd,
            settings=s.settings,
            scratch_dir=s.scratch.path,
            session_id=s.id,
            checkpointer=s.checkpoints if s.settings.checkpoints.enabled else None,
            services=s.services,
            request_mode=s.set_mode,
        )

    async def _execute_tool(
        self, block: dict[str, Any], emit, *, pre_approved: bool = False, interactive: bool = True
    ) -> ToolOutput:
        s = self.session
        name, call_id = block["name"], block["id"]
        args = block.get("input")
        tool = s.tools.get(name)
        # Every outcome, including a rejected call, is announced with tool_start and
        # tool_result so a client never sees a call that silently vanished.
        if tool is None:
            emit(
                Event(
                    "tool_start", {"id": call_id, "name": name, "input": args, "description": name}
                )
            )
            return self._finish(
                call_id,
                name,
                ToolOutput(f"unknown tool '{name}'. Available: {', '.join(s.tools.names())}", True),
                emit,
            )
        problem = None
        if not isinstance(args, dict):
            problem, args = f"arguments for {name} must be a JSON object", {}
        elif "_raw_arguments" in args:
            problem = (
                f"the arguments for {name} were not valid JSON: {str(args['_raw_arguments'])[:200]}"
            )
        else:
            problem = validate_args(tool.input_schema, args)
            problem = f"invalid arguments for {name}: {problem}" if problem else None
        if problem:
            emit(
                Event("tool_start", {"id": call_id, "name": name, "input": {}, "description": name})
            )
            return self._finish(call_id, name, ToolOutput(problem, True), emit)

        description = tool.describe(args)
        emit(
            Event(
                "tool_start",
                {"id": call_id, "name": name, "input": args, "description": description},
            )
        )

        pre = await s.hooks.run("pre_tool_use", {"tool_name": name, "tool_input": args})
        for warning in pre.warnings:
            emit(Event("warning", {"message": warning}))
        if pre.blocked:
            return self._finish(
                call_id, name, ToolOutput(f"blocked by hook: {pre.reason}", True), emit
            )
        specific = self._specific_event(tool)
        hook_payload = {"tool_name": name, "tool_input": args, "target": tool.match_target(args)}
        if specific:
            pre2 = await s.hooks.run(f"pre_{specific}", hook_payload)
            for warning in pre2.warnings:
                emit(Event("warning", {"message": warning}))
            if pre2.blocked:
                return self._finish(
                    call_id, name, ToolOutput(f"blocked by hook: {pre2.reason}", True), emit
                )

        decision = s.permissions.check(tool, args)
        strict = s.settings.permissions.strict  # a hook may not answer for the person
        if decision.action == "ask" and not strict and s.hooks.has("permission_request"):
            # A permission_request hook may answer instead of a person.
            verdict = await s.hooks.run(
                "permission_request", {**hook_payload, "reason": decision.reason}
            )
            if verdict.decision == "allow" and not verdict.blocked:
                from praxis.runtime.permissions.engine import Decision

                decision = Decision("allow", f"allowed by hook: {verdict.reason}".strip())
            elif verdict.decision == "deny" or verdict.blocked:
                from praxis.runtime.permissions.engine import Decision

                decision = Decision("deny", f"denied by hook: {verdict.reason}".strip())
        decision = await self._auto_classify(tool, name, args, decision, emit)
        if decision.action == "deny":
            await s.hooks.run("permission_denied", {**hook_payload, "reason": decision.reason})
            return self._finish(call_id, name, ToolOutput(f"denied: {decision.reason}", True), emit)
        if decision.action == "ask" and not pre_approved and not interactive:
            return self._finish(
                call_id,
                name,
                ToolOutput(
                    f"approval required ({decision.reason}): re-send with approved=true, "
                    "or add an allow rule",
                    True,
                ),
                emit,
            )
        if decision.action == "ask":
            request = PermissionRequest(
                uuid.uuid4().hex[:8], name, tool.match_target(args), description, decision.reason
            )
            proposal = self._edit_proposal(name, args)
            emit(
                Event(
                    "permission_request",
                    {
                        "id": request.id,
                        "tool": name,
                        "description": description,
                        "reason": decision.reason,
                        **({"proposal": proposal} if proposal else {}),
                    },
                )
            )
            try:
                if pre_approved:
                    # A person invoked this directly (IDE save, SDK call with approved=true):
                    # their action is the approval. Deny rules and hooks have already applied.
                    from praxis.runtime.permissions import Answer

                    answer = Answer(True, message="approved by the caller")
                else:
                    if s.hooks.has("notification"):
                        await s.hooks.run(
                            "notification",
                            {"kind": "permission", "message": f"approval needed: {description}"},
                        )
                    answer = await self.prompter.ask(request)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - a broken prompter must fail closed
                from praxis.runtime.permissions import Answer

                answer = Answer(False, message=f"the approval prompt failed: {exc}")
            emit(Event("permission_result", {"id": request.id, "allowed": answer.allow}))
            if not answer.allow:
                why = f" ({answer.message})" if answer.message else ""
                await s.hooks.run(
                    "permission_denied", {**hook_payload, "reason": f"the user declined{why}"}
                )
                return self._finish(
                    call_id, name, ToolOutput(f"the user declined{why}", True), emit
                )
            if answer.remember:
                s.permissions.remember(tool, tool.match_target(args))
            if answer.content is not None and name in ("write_file", "edit_file"):
                # The person accepted only part of the change: write their version.
                writer = s.tools.get("write_file")
                if writer is not None:
                    tool, name = writer, "write_file"
                    args = {"path": args["path"], "content": answer.content}

        try:
            output = await tool.run(args, self._context())
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - tool failures go back to the model
            output = ToolOutput(f"{type(exc).__name__}: {exc}", is_error=True)
        if not isinstance(output, ToolOutput):
            output = ToolOutput(str(output))

        post = await s.hooks.run(
            "post_tool_use",
            {
                "tool_name": name,
                "tool_input": args,
                "tool_output": output.text[:4000],
                "is_error": output.is_error,
            },
        )
        if post.context:
            output.text += "\n" + "\n".join(f"[hook] {c}" for c in post.context)
        if specific:
            post2 = await s.hooks.run(
                f"post_{specific}",
                {**hook_payload, "tool_output": output.text[:4000], "is_error": output.is_error},
            )
            if post2.context:
                output.text += "\n" + "\n".join(f"[hook] {c}" for c in post2.context)
        if output.is_error:
            await s.hooks.run(
                "post_tool_use_failure", {**hook_payload, "error": output.text[:4000]}
            )
            await s.hooks.run(
                "on_error", {**hook_payload, "error": output.text[:4000], "source": "tool"}
            )
        elif tool.category is Category.EDIT:
            # The agent's own writes are not "changed outside" for file_changed.
            mtimes = s.services.setdefault("file_mtimes", {})
            for raw in tool.paths(args):
                with contextlib.suppress(OSError):
                    resolved = str(self._context().resolve(raw))
                    mtimes[resolved] = Path(resolved).stat().st_mtime
        elif s.settings.memory.load_module_instructions:
            notes = self._module_instructions(tool, args)
            if notes:
                output.text += notes
        return self._finish(call_id, name, output, emit)

    @staticmethod
    def _specific_event(tool) -> str | None:
        if tool.category is Category.EDIT:
            return "file_edit"
        if tool.name == "bash":
            return "command"
        return None

    def _module_instructions(self, tool, args: dict[str, Any]) -> str:
        """PRAXIS.md files in the touched file's folders (below the project root), once each."""
        s = self.session
        loaded: set[str] = s.services.setdefault("loaded_module_memory", set())
        root = (s.original_cwd or s.cwd).resolve()
        found: list[str] = []
        budget = s.settings.memory.module_instructions_max_chars
        for raw in tool.paths(args):
            path = Path(raw).expanduser()
            path = (path if path.is_absolute() else s.cwd / path).resolve()
            folder = path if path.is_dir() else path.parent
            chain = []
            while folder != root and is_inside(folder, root):
                chain.append(folder)
                folder = folder.parent
            for directory in reversed(chain):  # outermost first
                for name in s.settings.memory.filenames:
                    candidate = directory / name
                    key = str(candidate)
                    if key in loaded or not candidate.is_file():
                        continue
                    loaded.add(key)
                    text = candidate.read_text(encoding="utf-8", errors="replace")[:budget]
                    found.append(
                        f'<module_instructions path="{candidate}">\n{text}\n</module_instructions>'
                    )
        return ("\n\n" + "\n".join(found)) if found else ""

    @staticmethod
    def _finish(call_id: str, name: str, output: ToolOutput, emit) -> ToolOutput:
        emit(
            Event(
                "tool_result",
                {
                    "id": call_id,
                    "name": name,
                    "output": output.text[:4000],
                    "is_error": output.is_error,
                },
            )
        )
        return output

    def _edit_proposal(self, name: str, args: dict) -> dict | None:
        """Before/after text of a proposed file change, for per-hunk review in a UI."""
        if name not in ("write_file", "edit_file") or "path" not in args:
            return None
        path = self._context().resolve(str(args["path"]))
        before = ""
        if path.is_file():
            if path.stat().st_size > 400_000:
                return None
            before = path.read_text(encoding="utf-8", errors="replace")
        if name == "write_file":
            after = str(args.get("content", ""))
        else:
            old, new = str(args.get("old_string", "")), str(args.get("new_string", ""))
            if not old or old not in before:
                return None
            after = (
                before.replace(old, new) if args.get("replace_all") else before.replace(old, new, 1)
            )
        return {"path": str(args["path"]), "before": before, "after": after}

    # -- auto-mode classifier --------------------------------------------------------- #

    async def _auto_classify(self, tool, name: str, args: dict, decision, emit):
        """In auto mode with the model classifier, a model decides what the rules would ask."""
        from praxis.runtime.permissions.engine import Decision

        s = self.session
        cfg = s.settings.permissions.auto_mode
        if s.permissions.mode != "auto" or cfg.classifier != "model":
            return decision
        judge_allowed = cfg.classify_all_shell and name in ("bash", "powershell")
        if decision.action != "ask" and not (decision.action == "allow" and judge_allowed):
            return decision
        from praxis.runtime.models.base import ModelRequest
        from praxis.runtime.permissions.classifier import SYSTEM, build_prompt, parse_verdict

        prompt = build_prompt(cfg, name, args, str(s.cwd), decision.reason)
        try:
            model = self.model
            if cfg.model and s.settings.model.provider != "scripted":
                from praxis.runtime.models.factory import create_model

                model = create_model(s.settings.model.model_copy(update={"name": cfg.model}))
            reply = await self.side_complete(
                ModelRequest(system=SYSTEM, messages=[Message.user(prompt)], max_tokens=300),
                model,
            )
            text = "".join(b.get("text", "") for b in reply.blocks if b.get("type") == "text")
            verdict, why = parse_verdict(text)
        except Exception as exc:  # noqa: BLE001 - a broken classifier asks, never allows
            verdict, why = "ask", f"classifier failed: {exc}"
        emit(Event("auto_mode_decision", {"tool": name, "verdict": verdict, "reason": why}))
        if verdict == "allow":
            return Decision("allow", f"auto mode classifier: {why}")
        if verdict == "deny":
            return Decision("deny", f"auto mode classifier (hard deny): {why}")
        return Decision("ask", f"auto mode classifier wants a person: {why}")

    async def side_complete(self, request, model=None):
        """A model call outside the turn (suggestions, /btw, hooks, the classifier):
        counted in the session and in the usage ledger like any other call."""
        client = model or self.model
        self.usage_ledger.settings = self.session.settings
        self.usage_ledger.check()
        reply = await client.complete(request)
        self.session.usage.add(reply.usage)
        self.usage_ledger.record(
            self.session.id,
            getattr(client, "name", "") or self.session.settings.model.name,
            reply.usage.input_tokens,
            reply.usage.output_tokens,
        )
        return reply

    # -- hook evaluators -------------------------------------------------------------- #

    async def _hook_prompt(self, prompt: str, model_name: str | None) -> str:
        from praxis.runtime.hooks.runner import HOOK_JUDGE_SYSTEM
        from praxis.runtime.models.base import ModelRequest

        reply = await self.side_complete(
            ModelRequest(system=HOOK_JUDGE_SYSTEM, messages=[Message.user(prompt)], max_tokens=600)
        )
        return "".join(b.get("text", "") for b in reply.blocks if b.get("type") == "text")

    async def _hook_agent(self, brief: str) -> str:
        result = await self._spawn_subagent("hook verifier", brief, True, _from_hook=True)
        return result.get("report") or result.get("error") or ""

    def _hook_rule_matches(self, rule: str, tool_name: str, args: dict) -> bool:
        from praxis.runtime.permissions.rules import Rule

        tool = self.session.tools.get(tool_name)
        if tool is None:
            return False
        try:
            return Rule.parse(rule).matches(tool, tool.match_target(args))
        except Exception:  # noqa: BLE001 - a malformed rule never matches
            return False

    def _active_specs(self) -> list[dict[str, Any]]:
        """Tool specs sent to the model: deferred tools stay out until tool_search loads them."""
        from fnmatch import fnmatch

        s = self.session
        cfg = s.settings.tools
        tools = list(s.tools)
        mcp = [t for t in tools if t.name.startswith("mcp__")]
        deferred = {
            t.name: t
            for t in tools
            if any(fnmatch(t.name, pat) for pat in cfg.deferred)
            or (t in mcp and len(mcp) > cfg.defer_mcp_over)
        }
        s.services["deferred_tools"] = deferred
        loaded = s.services.get("loaded_tools", set())
        return [t.spec() for t in tools if t.name not in deferred or t.name in loaded]

    def _monitor_wake(self, monitor_id: str, line: str) -> None:
        """A monitor line while nobody is talking to the agent wakes it (REPL/server inbox)."""
        if self._busy.locked():
            return  # a running turn sees the line as a notice at its next step
        pending = self.session.services.setdefault("monitor_wakes", set())
        if monitor_id in pending:
            return
        pending.add(monitor_id)
        self.session.inbox.put_nowait(
            (f"monitor:{monitor_id}", f"Monitor {monitor_id} reported new output; review it.")
        )

    async def expand_skill_shell(self, text: str) -> str:
        """Runs !`command` injections in a skill or command body; output replaces them.

        Each command passes the pre_skill_shell_command hook and the permission rules; one
        that would need approval is not run (nobody can be asked mid-expansion).
        """
        import re

        from praxis.runtime.kernel.shell import run_command

        s = self.session
        pattern = re.compile(r"!`([^`\n]+)`")
        if not pattern.search(text):
            return text
        bash = s.tools.get("bash")
        parts, last = [], 0
        for match in pattern.finditer(text):
            parts.append(text[last : match.start()])
            last = match.end()
            command = match.group(1).strip()
            hook = await s.hooks.run(
                "pre_skill_shell_command", {"command": command, "target": command}
            )
            if hook.blocked:
                parts.append(f"[blocked: {hook.reason}]")
                continue
            decision = s.permissions.check(bash, {"command": command}) if bash else None
            if decision is None or decision.action != "allow":
                why = decision.reason if decision else "bash is disabled"
                parts.append(f"[not run: {why}]")
                continue
            result = await run_command(
                command, cwd=s.cwd, shell=s.settings.tools.bash.shell, timeout=60
            )
            parts.append(result.output.strip())
        parts.append(text[last:])
        return "".join(parts)

    async def _report_changed_files(self) -> None:
        """file_changed: files the agent read that changed on disk since (outside the agent)."""
        s = self.session
        if not s.hooks.has("file_changed"):
            return
        seen: dict[str, float] = s.services.setdefault("file_mtimes", {})
        for raw in list(s.services.get("read_files", set()) or []):
            try:
                mtime = Path(raw).stat().st_mtime
            except OSError:
                continue
            before = seen.get(raw)
            seen[raw] = mtime
            if before is not None and mtime != before:
                await s.hooks.run("file_changed", {"target": raw, "path": raw})

    # -- questions and subagents ----------------------------------------------------- #

    async def _ask_question(self, questions: list[dict]) -> tuple[bool, dict[str, str]]:
        """Shows structured questions to whoever answers prompts; returns their answers."""
        from praxis.runtime.tools.builtin.interact import answers_from_message

        s = self.session
        request = PermissionRequest(
            uuid.uuid4().hex[:8],
            "ask_user_question",
            "",
            json.dumps(questions),
            "The agent has a question",
            kind="question",
        )
        elicit = await s.hooks.run("elicitation", {"questions": questions})
        if elicit.blocked:
            return False, {}
        s.emit(
            "permission_request",
            id=request.id,
            tool="ask_user_question",
            description=questions[0]["question"],
            reason=request.reason,
            kind="question",
            questions=questions,
        )
        try:
            answer = await self.prompter.ask(request)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - a broken prompter means no answer
            return False, {}
        answers = answers_from_message(answer.message) if answer.allow else {}
        s.emit("permission_result", id=request.id, allowed=bool(answers), answers=answers)
        await s.hooks.run("elicitation_result", {"questions": questions, "answers": answers})
        return bool(answers), answers

    async def _spawn_subagent(
        self,
        description: str,
        prompt: str,
        read_only: bool | None = None,
        *,
        _from_hook: bool = False,
        **options: Any,
    ) -> dict:
        """Runs a child agent with a fresh context; its usage counts toward this session."""
        return await self.subagents.spawn(
            description, prompt, read_only=read_only, from_hook=_from_hook, **options
        )

    # -- plan approval -------------------------------------------------------------- #

    async def _plan_approval(self, plan: str) -> tuple[bool, str]:
        s = self.session
        policy = s.settings.permissions.plan_approval
        if policy == "deny":
            return False, "plan approval is disabled by configuration"
        approved, feedback = True, ""
        if policy == "ask":
            request = PermissionRequest(
                uuid.uuid4().hex[:8], "exit_plan_mode", "", plan, "Approve this plan?", kind="plan"
            )
            s.emit(
                "permission_request",
                id=request.id,
                tool="exit_plan_mode",
                description=plan,
                reason=request.reason,
                kind="plan",
            )
            try:
                answer = await self.prompter.ask(request)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                return False, f"the approval prompt failed: {exc}"
            s.emit("permission_result", id=request.id, allowed=answer.allow)
            approved, feedback = answer.allow, answer.message
        if approved:
            s.set_mode(s.settings.permissions.after_plan_mode)
            if s.scratchpad and s.settings.scratchpad.auto_update:
                with contextlib.suppress(Exception):
                    s.scratchpad.record("Plans", " ".join(plan.split())[:1500])
        return approved, feedback


def pretty(data: Any) -> str:
    return json.dumps(data, indent=2, default=str)
