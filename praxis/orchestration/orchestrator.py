# praxis/orchestration/orchestrator.py
"""The Orchestrator (spec §3, §7, §8, §9, §14), executed by LangGraph.

Turns a `Task`'s intent into a materialized checklist and drives it
through an execution graph, pausing for approval on any `mutating`
step.

**Phase 21: migrated onto LangGraph.** The previous engine was a
hand-rolled level-by-level driver - `compute_levels()` grouped steps
into dependency levels, each level ran under `asyncio.gather`, and
pauses were managed with in-memory bookkeeping (`paused_index`,
`pending_args`) plus a bespoke checkpoint serializer. LangGraph now
owns execution (`praxis.orchestration.graph_engine`), which changes four
things concretely:

1. **The DAG is the graph.** One node per `PlanStep`, edges from
   `depends_on`; LangGraph's superstep model runs independent steps
   concurrently on its own.
2. **A pause is a real `interrupt()`**, resumed with
   `Command(resume=...)`. LangGraph replays the interrupted node from
   its start, so the approval check and the action it guards stay in
   *one* function rather than being split across a pause site and a
   separate resume path that had to reconstruct the same arguments.
3. **Checkpointing is the library's** (`praxis.orchestration.checkpoint`
   implements LangGraph's `BaseCheckpointSaver` over Praxis's own
   Postgres store). The previous serializer degraded unserializable
   values to `repr()`; LangGraph's handles them properly.
4. **Replay/time-travel** (`replay_history`) is now available for
   tasks, which it was not before.

**What did NOT change, deliberately.** Every security-relevant
decision is still made here, in this module, and was carried across
unmodified rather than rewritten:

- risk tiering (`should_pause_for_approval`);
- identity-bound approval records, including the argument-hash
  re-verification that makes an approval un-replayable against
  different arguments;
- tenancy on every write;
- the two-layer execution-mode enforcement;
- audit logging of every decision;
- capability synthesis for an unregistered skill;
- output validation, the tool-result cache, and the
  prior-context URL allow-list.

`compute_levels()` is still used - not to execute, but to *validate*:
LangGraph would happily build a cyclic graph, and a plan with a cycle
or an out-of-range dependency must fail with a clear "invalid plan"
error before anything runs.
"""

from __future__ import annotations

import contextlib
import functools
import inspect
from typing import Any

import structlog

from praxis.agents.planner import CANNOT_FULFIL, Planner
from praxis.capabilities.execution_mode import (
    ExecutionMode,
    visible_skills,
)
from praxis.capabilities.skill import Skill
from praxis.config import Settings
from praxis.core.events import TaskEventBus, task_event_bus, task_state_snapshot
from praxis.core.execution_graph import PlanStep, compute_levels
from praxis.core.interfaces import Connector, GraphStore
from praxis.observability.logging import bind_correlation_id
from praxis.observability.tracing import start_span
from praxis.orchestration.approvals import ApprovalMixin
from praxis.orchestration.checkpoint import PraxisCheckpointSaver
from praxis.orchestration.completion import CompletionGate
from praxis.orchestration.episodes import EpisodicMemoryMixin
from praxis.orchestration.graph_engine import build_task_graph
from praxis.orchestration.harness import Attempt, Ledger, RetryRefused, StopCause
from praxis.orchestration.state import (
    NEWLINE,
    TERMINAL_STATUSES,
    AttemptOutcome,
    CapabilityFactoryLike,
    ConnectorRegistryLike,
    SkillRegistryLike,
    TaskContext,
    describe_step,
    extract_urls,
    plan_to_json,
    preset_plan,
)
from praxis.orchestration.step_execution import StepExecutionMixin
from praxis.persistence.db import PostgresStore
from praxis.persistence.models import Task
from praxis.security.audit import AuditLogger
from praxis.security.principal import SYSTEM_PRINCIPAL, Principal
from praxis.skills.delegate import release_delegation_state

_logger = structlog.get_logger(__name__)


class Orchestrator(StepExecutionMixin, ApprovalMixin, EpisodicMemoryMixin):
    def __init__(
        self,
        store: PostgresStore,
        planner: Planner,
        skills: SkillRegistryLike,
        capability_factory: CapabilityFactoryLike | None = None,
        event_bus: TaskEventBus | None = None,
        connector_registry: ConnectorRegistryLike | None = None,
        graph_store: GraphStore | None = None,
        audit_logger: AuditLogger | None = None,
        approval_ttl_seconds: int | None = None,
        checkpointer: Any | None = None,
        retain_checkpoints: bool | None = None,
        max_replan_attempts: int | None = None,
        completion_gate: CompletionGate | None = None,
    ) -> None:
        self._store = store
        self._planner = planner
        self._skills = skills
        self._capability_factory = capability_factory
        self._event_bus = event_bus if event_bus is not None else task_event_bus
        self._connector_registry = connector_registry
        self._graph_store = graph_store
        self._audit = audit_logger if audit_logger is not None else AuditLogger(store)
        self._approval_ttl_seconds = approval_ttl_seconds
        # LangGraph checkpointing over Praxis's own store. Defaulting
        # to a real one means every caller gains durable pause/resume
        # with no constructor change.
        self._checkpointer = (
            checkpointer if checkpointer is not None else PraxisCheckpointSaver(store)
        )
        self._retain_checkpoints = retain_checkpoints
        self._max_replan_attempts_override = max_replan_attempts
        self._contexts: dict[str, TaskContext] = {}
        # The completion gate (`praxis.orchestration.completion`). The default
        # runs only its deterministic checks; a deployment that wants
        # a model to judge whether the result answers the intent
        # passes a gate built with a reviewing `Critic`. Opt-in by
        # construction so no test double ever makes a network call.
        self._gate = completion_gate if completion_gate is not None else CompletionGate()
        # One evidence ledger per task being driven. Owned by
        # `drive_task`, which creates it before the first attempt and
        # drops it when it returns - NOT by `_release_thread`, which
        # runs after every attempt and would lose the earlier ones.
        self._ledgers: dict[str, Ledger] = {}

    @functools.cached_property
    def _planner_accepts_prior_failures(self) -> bool:
        """Whether this planner can be shown why the last attempt failed.

        `Planner.plan` grew a `prior_failures` argument when re-planning
        was added, but the orchestrator accepts *any* object with a
        `plan` method - an alternative planner, or a test double - and
        several predate the argument. Passing it unconditionally turned
        every such planner's first call into a `TypeError`, which then
        surfaced as "planning failed" rather than as the incompatibility
        it actually was.

        So it is passed only when it is both supported and non-empty,
        and a planner without it simply does not re-plan: re-planning
        blind would re-run the same inputs through the same planner and
        get the same plan, spending a model call to reproduce the
        failure.
        """
        try:
            signature = inspect.signature(self._planner.plan)
        except (TypeError, ValueError):  # pragma: no cover - builtins/C callables
            return False
        parameters = signature.parameters
        return "prior_failures" in parameters or any(
            parameter.kind is inspect.Parameter.VAR_KEYWORD for parameter in parameters.values()
        )

    @functools.cached_property
    def _planner_accepts_prior_episodes(self) -> bool:
        """Whether this planner can be shown what similar past runs did.

        Probed for the same reason as
        `_planner_accepts_prior_failures`: the orchestrator accepts any
        object with a `plan` method, and an alternative planner that
        predates episodic recall must keep working rather than fail on
        an argument it never declared.
        """
        try:
            signature = inspect.signature(self._planner.plan)
        except (TypeError, ValueError):  # pragma: no cover - builtins/C callables
            return False
        parameters = signature.parameters
        return "prior_episodes" in parameters or any(
            parameter.kind is inspect.Parameter.VAR_KEYWORD for parameter in parameters.values()
        )

    @functools.cached_property
    def _planner_accepts_refuted_claims(self) -> bool:
        """Whether this planner can be shown the ledger's verdicts.

        Same probe, same reason, as `_planner_accepts_prior_failures`.
        """
        try:
            signature = inspect.signature(self._planner.plan)
        except (TypeError, ValueError):  # pragma: no cover - builtins/C callables
            return False
        parameters = signature.parameters
        return "refuted_claims" in parameters or any(
            parameter.kind is inspect.Parameter.VAR_KEYWORD for parameter in parameters.values()
        )

    @property
    def _planner_accepts_synthesis_flag(self) -> bool:
        """Whether this planner can be told that new skills cannot be built."""
        try:
            signature = inspect.signature(self._planner.plan)
        except (TypeError, ValueError):  # pragma: no cover - builtins/C callables
            return False
        parameters = signature.parameters
        return "synthesis_available" in parameters or any(
            parameter.kind is inspect.Parameter.VAR_KEYWORD for parameter in parameters.values()
        )

    @property
    def _max_replan_attempts(self) -> int:
        """How many times a failed plan may be corrected and retried.

        Bounded, and deliberately small. Each retry is a real model call
        against the same intent; a plan that is still failing on the
        third attempt is usually failing for a reason more attempts
        cannot fix (a missing credential, an absent data source), and
        spending more calls on it turns one clear failure into an
        expensive one.
        """
        if self._max_replan_attempts_override is not None:
            return self._max_replan_attempts_override
        try:
            return int(Settings().max_replan_attempts)
        except Exception:  # noqa: BLE001 - unconfigured falls back to the default
            return 2

    @property
    def _retains_checkpoints(self) -> bool:
        """Whether a finished task keeps its replayable history.

        Read from `Settings` on demand rather than at construction, so a
        deployment that flips it does not need every long-lived
        Orchestrator rebuilt. Falls back to retaining: losing a failed
        run's history is worse than keeping rows, and a Settings that
        cannot be constructed must not silently turn the debug feature
        off.
        """
        if self._retain_checkpoints is not None:
            return self._retain_checkpoints
        try:
            from praxis.config import Settings as _Settings

            return bool(_Settings().retain_checkpoints_after_completion)
        except Exception:  # noqa: BLE001 - see docstring: fail toward retention
            return True

    async def _release_thread(self, task_id: str) -> None:
        """Drops a terminal task's in-memory context, and its checkpoints
        only when history is not being retained."""
        self._contexts.pop(task_id, None)
        # The delegation tree is per-task and lives at module scope in
        # the delegate skill (it cannot be carried on `TaskContext`,
        # which a skill never sees). Dropping it here is what stops a
        # long-lived process accumulating one node per delegation.
        release_delegation_state(task_id)
        if not self._retains_checkpoints:
            await self._checkpointer.adelete_thread(task_id)

    async def prune_task_history(self, task_id: str) -> None:
        """Deletes a finished task's checkpoints explicitly.

        The escape hatch for the retention default: an operator (or a
        scheduled sweeper) reclaims the space for a run nobody needs to
        replay any more. Deliberately not automatic - see
        `Settings.retain_checkpoints_after_completion`.
        """
        await self._checkpointer.adelete_thread(task_id)

    # ------------------------------------------------------------------ #
    # Small helpers
    # ------------------------------------------------------------------ #

    async def _record_skill_used(self, task_id: str, skill_name: str, tenant_id: str) -> None:
        if self._graph_store is None:
            return
        await self._graph_store.add_edge(
            source=task_id, relation="used_skill", target=skill_name, tenant_id=tenant_id
        )

    async def _publish_state(self, task: Task) -> None:
        """Publishes a live snapshot to any `WS /tasks/{id}/stream`
        subscriber, right after a commit that changed real state."""
        await self._event_bus.publish(task.id, task_state_snapshot(task))

    async def _update_checklist(
        self, task_id: str, index: int, *, status: str, reason: str | None = None
    ) -> None:
        """Marks one checklist item and publishes the change.

        Loads the row fresh each time because steps run concurrently:
        two nodes finishing together must not overwrite each other's
        checklist update, and re-reading inside the transaction is what
        prevents that. The list is reassigned rather than mutated in
        place so SQLAlchemy's change tracking on the plain `JSON`
        column actually sees the write.
        """
        async with self._store.session() as session:
            task = await session.get(Task, task_id)
            if task is None:  # pragma: no cover - defensive
                return
            checklist = [dict(item) for item in task.checklist]
            if index < len(checklist):
                checklist[index] = {**checklist[index], "status": status, "reason": reason}
                task.checklist = checklist
            await session.commit()
        await self._publish_state(task)

    async def _fail_task(
        self, task_id: str, message: str, *, checklist: list[dict[str, Any]] | None = None
    ) -> None:
        async with self._store.session() as session:
            task = await session.get(Task, task_id)
            assert task is not None
            if checklist is not None:
                task.checklist = checklist
            task.status = "failed"
            task.result = {"error": message}
            await session.commit()
        await self._publish_state(task)
        # Retained by default: a failed run is the one an operator most
        # wants to replay, so its history outlives it unless the
        # deployment opted out.
        await self._release_thread(task_id)

    @staticmethod
    def _build_result(
        steps: list[PlanStep],
        results: dict[int, Any],
        checklist: list[dict[str, Any]],
    ) -> dict[str, Any]:
        completed = sum(1 for item in checklist if item["status"] == "completed")
        steps_summary = [
            {
                "step": index,
                "skill": step.skill_name,
                "status": checklist[index]["status"] if index < len(checklist) else "unknown",
                "output": results.get(index),
            }
            for index, step in enumerate(steps)
        ]
        return {
            "summary": f"Task completed: {completed}/{len(checklist)} step(s) completed.",
            "steps": steps_summary,
        }

    # ------------------------------------------------------------------ #
    # The per-step node body - where every security control lives
    # ------------------------------------------------------------------ #

    # ------------------------------------------------------------------ #
    # Public API
    # ------------------------------------------------------------------ #

    async def create_task(
        self,
        intent_text: str,
        *,
        connector_name: str | None = None,
        principal: Principal = SYSTEM_PRINCIPAL,
        mode: ExecutionMode = ExecutionMode.EXECUTE,
        conversation_id: str | None = None,
        plan: list[dict[str, Any]] | None = None,
    ) -> str:
        """Persists the task and returns its id, WITHOUT running it.

        `plan` (stored-plan JSON, `plan_to_json`'s shape) makes the first attempt
        run exactly those steps instead of asking the planner - how "Run this plan"
        executes a plan a person already read. Retries still re-plan.

        Split out of `start_task` so a caller can hand the id to a
        client before the work begins. `start_task` awaited the whole
        run, so the id - the only thing a progress stream can subscribe
        to - arrived when there was nothing left to watch.

        `connector_name` is stored on the row rather than kept in the
        caller's memory, so a task resumed in a fresh process reaches
        the same data source instead of silently losing it.
        """
        async with self._store.session() as session:
            task = Task(
                tenant_id=principal.tenant_id,
                created_by_user_id=principal.user_id,
                intent_text=intent_text,
                conversation_id=conversation_id,
                connector_name=connector_name,
                status="pending",
                mode=mode.value,
                checklist=[],
                plan=list(plan or []),
            )
            session.add(task)
            await session.commit()
            task_id = task.id
            correlation_id = task.correlation_id

        with bind_correlation_id(correlation_id):
            _logger.info(
                "task_started",
                task_id=task_id,
                intent_text=intent_text,
                connector_name=connector_name,
                mode=mode.value,
                principal=principal.describe(),
            )
        await self._audit.record(
            principal=principal,
            action="task:create",
            resource_type="task",
            resource_id=task_id,
            detail={"intent_text": intent_text, "mode": mode.value, "connector": connector_name},
            correlation_id=correlation_id,
        )
        return task_id

    async def drive_task(self, task_id: str, *, principal: Principal = SYSTEM_PRINCIPAL) -> str:
        """Plans and executes a task, correcting itself if it fails.

        A first plan is frequently wrong in a way the failure itself
        explains - a query against a column that does not exist comes
        back naming the columns that do. Stopping there turns a
        recoverable mistake into a non-answer, so a failed attempt is
        fed back to the planner and retried, bounded by
        `Settings.max_replan_attempts`.

        What is deliberately NOT retried:

        - a task that PAUSED for approval, which has not failed and is
          waiting on a person;
        - a task that was cancelled, where retrying would override the
          decision to stop;
        - a plan that produced the same failure twice, which is a sign
          the model is not learning from the error rather than a reason
          to spend another attempt on it;
        - a planner that cannot be told what went wrong (see
          `_planner_accepts_prior_failures`), because re-planning blind
          reproduces the identical plan by construction.
        """
        with self._drive_slot(task_id):
            ledger = Ledger(task_id)
            self._ledgers[task_id] = ledger
            try:
                return await self._drive_with_ledger(task_id, ledger, principal=principal)
            finally:
                self._ledgers.pop(task_id, None)

    async def _drive_with_ledger(
        self, task_id: str, ledger: Ledger, *, principal: Principal
    ) -> str:
        attempt = 0
        prior_failures = ""
        while True:
            outcome = await self._drive_attempt(
                task_id, principal=principal, prior_failures=prior_failures, ledger=ledger
            )
            attempt += 1
            if outcome.status != "failed":
                if outcome.status == "completed":
                    ledger.stop(StopCause.GOAL_REACHED)
                elif outcome.status == "cancelled":
                    ledger.stop(StopCause.CANCELLED)
                else:
                    ledger.stop(StopCause.PAUSED)
                await self._persist_ledger(task_id, ledger)
                return task_id
            if outcome.stalled:
                # `_drive_attempt` refused the plan as a repeat of a
                # refuted one and already wrote the blocker.
                return task_id
            if attempt > self._max_replan_attempts:
                ledger.stop(
                    StopCause.ATTEMPTS_EXHAUSTED,
                    detail=(
                        f"{attempt} attempt(s) made; the limit is {self._max_replan_attempts + 1}"
                    ),
                )
                await self._write_blocker(task_id, ledger)
                return task_id
            if not self._planner_accepts_prior_failures:
                with bind_correlation_id(outcome.correlation_id):
                    _logger.info(
                        "task_replan_unavailable_planner_cannot_see_failures",
                        task_id=task_id,
                        planner=type(self._planner).__name__,
                    )
                ledger.stop(
                    StopCause.PLANNER_CANNOT_REPLAN,
                    detail=(
                        f"planner {type(self._planner).__name__} cannot be shown "
                        "what failed, so re-planning would reproduce the same plan"
                    ),
                )
                await self._write_blocker(task_id, ledger)
                return task_id
            if outcome.failure_text and outcome.failure_text == prior_failures:
                # The same plan failed the same way. Another attempt
                # would spend a model call to learn nothing.
                with bind_correlation_id(outcome.correlation_id):
                    _logger.info(
                        "task_replan_abandoned_repeat_failure",
                        task_id=task_id,
                        attempt=attempt,
                    )
                ledger.stop(
                    StopCause.STALLED,
                    detail="the same plan failed the same way twice",
                )
                await self._write_blocker(task_id, ledger)
                return task_id
            prior_failures = outcome.failure_text

            # The failed attempt's graph state must not be resumed.
            #
            # LangGraph keys a checkpoint by thread, and the thread is
            # the task id, so without this the retry picked up exactly
            # where the failure left off - carrying the old `errors`
            # channel forward, which then settled the task as failed
            # even though the corrected plan had just succeeded. A
            # re-plan is a new execution of a new plan, so it starts
            # from nothing.
            await self._checkpointer.adelete_thread(task_id)
            self._contexts.pop(task_id, None)

            with bind_correlation_id(outcome.correlation_id):
                _logger.info(
                    "task_replanning_after_failure",
                    task_id=task_id,
                    attempt=attempt,
                    max_attempts=self._max_replan_attempts,
                )

    async def _persist_ledger(self, task_id: str, ledger: Ledger) -> None:
        """Writes the ledger to its task row. Never raises: a task that
        finished must not be reported as failed because its history
        could not be saved."""
        try:
            async with self._store.session() as session:
                task = await session.get(Task, task_id)
                if task is None:
                    return
                task.ledger = ledger.to_dict()
                await session.commit()
        except Exception as exc:  # noqa: BLE001 - see docstring
            _logger.warning("ledger_persist_failed", task_id=task_id, error=str(exc))

    @staticmethod
    def _missing_capability(steps: list[PlanStep], available: list[Skill]) -> dict[str, Any] | None:
        """The result for a plan that needs a skill nobody provides, or None.

        Covers both the planner saying so (`cannot_fulfil`) and the planner
        naming a skill that is not registered.
        """
        names = {skill.name for skill in available}
        unknown = [s for s in steps if s.skill_name not in names]
        if not unknown:
            return None
        declared = next((s for s in unknown if s.skill_name == CANNOT_FULFIL), None)
        if declared is not None:
            need = str(declared.args.get("missing") or "a capability this deployment lacks")
            reason = str(declared.args.get("reason") or "")
        else:
            need = ", ".join(sorted({s.skill_name for s in unknown}))
            reason = ""
        web_words = ("web", "news", "search", "internet", "browse", "url", "site", "online")
        hint = (
            "Turn on the web tools (PRAXIS_WEB_TOOLS_ENABLED=true; search uses Tavily when "
            "PRAXIS_TAVILY_API_KEY is set, otherwise DuckDuckGo)."
            if any(w in (need + " " + reason).lower() for w in web_words)
            and not {"web_search", "web_read"} & names
            else "Add a skill that does this, or enable capability synthesis (a Docker "
            "sandbox) so Praxis can build one for approval."
        )
        error = f"No available skill can do this: it needs {need}."
        return {
            "error": error,
            "summary": " ".join(part for part in (error, reason, hint) if part),
            "missing": need,
            "hint": hint,
            "available_skills": sorted(names),
        }

    async def _write_blocker(self, task_id: str, ledger: Ledger) -> None:
        """Attaches the harness's blocker to a stopped task's result.

        The blocker is the diagnosis - what was tried, what each
        attempt established, what was never reached - where the
        `error` field is only the last symptom.
        """
        async with self._store.session() as session:
            task = await session.get(Task, task_id)
            if task is None:
                return
            result = dict(task.result or {})
            result["blocker"] = ledger.blocker
            task.result = result
            task.ledger = ledger.to_dict()
            await session.commit()
        await self._publish_state(task)

    async def _outcome(self, task_id: str) -> AttemptOutcome:
        """Reads back what one attempt actually produced.

        From the row rather than from in-memory state, because that is
        what a retry has to reason about and what survives a restart.
        """
        async with self._store.session() as session:
            task = await session.get(Task, task_id)
        if task is None:
            return AttemptOutcome(status="failed", failure_text="", correlation_id="")

        result = task.result or {}
        errors = [str(e) for e in (result.get("errors") or [])]
        plan = task.plan or []
        failure_text = ""
        if errors:
            attempted = NEWLINE.join(
                f"  step {i}: {entry.get('skill_name')}({entry.get('args')})"
                for i, entry in enumerate(plan)
            )
            failure_text = (
                "The plan that was tried:"
                + NEWLINE
                + (attempted or "  (no plan was produced)")
                + NEWLINE
                + NEWLINE
                + "What went wrong:"
                + NEWLINE
                + NEWLINE.join(f"  - {e}" for e in errors)
            )
        return AttemptOutcome(
            status=task.status,
            failure_text=failure_text,
            correlation_id=task.correlation_id,
        )

    async def _drive_attempt(
        self,
        task_id: str,
        *,
        principal: Principal = SYSTEM_PRINCIPAL,
        prior_failures: str = "",
        ledger: Ledger | None = None,
    ) -> AttemptOutcome:
        """One plan-and-execute pass.

        `principal` is passed rather than reconstructed: the row records
        a tenant and a user id but not the roles, and rebuilding a
        principal from it would quietly hand the run broader or narrower
        rights than the caller actually has.
        """
        async with self._store.session() as session:
            task = await session.get(Task, task_id)
            if task is None:
                raise KeyError(f"no task with id '{task_id}'")
            intent_text = task.intent_text
            connector_name = task.connector_name
            mode = ExecutionMode(task.mode)
            correlation_id = task.correlation_id
            # Read before the status changes: a pre-set plan applies only while the
            # row is still `pending`, i.e. on the first attempt.
            preset = preset_plan(status=task.status, plan=task.plan)
            task.status = "planning"
            await session.commit()

        # Resolved once, up front - before the (real, expensive)
        # Planner call - so a typo'd connector fails fast and clearly.
        connector: Connector | None = None
        if connector_name is not None:
            if self._connector_registry is None:
                message = (
                    f"task requested connector '{connector_name}' but this Orchestrator has "
                    "no connector registry configured"
                )
                with bind_correlation_id(correlation_id):
                    _logger.error(
                        "task_connector_resolution_failed",
                        task_id=task_id,
                        connector_name=connector_name,
                        error=message,
                    )
                await self._fail_task(task_id, message, checklist=[])
                return await self._outcome(task_id)
            try:
                connector = self._connector_registry.get(connector_name)
            except KeyError as exc:
                with bind_correlation_id(correlation_id):
                    _logger.error(
                        "task_connector_resolution_failed",
                        task_id=task_id,
                        connector_name=connector_name,
                        error=str(exc),
                    )
                await self._fail_task(
                    task_id, f"unknown connector '{connector_name}': {exc}", checklist=[]
                )
                return await self._outcome(task_id)

        try:
            # Enforcement layer 1: under any mode that cannot mutate,
            # the Planner is never shown a mutating skill.
            # `prior_failures` is passed only on a retry, and only to a
            # planner that declares it: see
            # `_planner_accepts_prior_failures`. A first attempt calls
            # exactly the signature every planner has always had.
            plan_kwargs: dict[str, Any] = {"connector": connector}
            if prior_failures and self._planner_accepts_prior_failures:
                plan_kwargs["prior_failures"] = prior_failures
            recalled = await self._recall_episodes(intent_text, principal)
            if recalled and self._planner_accepts_prior_episodes:
                plan_kwargs["prior_episodes"] = recalled
            if ledger is not None and self._planner_accepts_refuted_claims:
                verdicts = ledger.refuted_summary()
                if verdicts:
                    plan_kwargs["refuted_claims"] = verdicts
            if self._planner_accepts_synthesis_flag:
                plan_kwargs["synthesis_available"] = self._capability_factory is not None
            from praxis.agents.custom import with_custom_agents

            if preset is not None:
                steps = preset
            else:
                steps = await self._planner.plan(
                    intent_text,
                    await with_custom_agents(
                        visible_skills(self._skills.all_skills(), mode), principal.tenant_id
                    ),
                    **plan_kwargs,
                )
        except Exception as exc:  # noqa: BLE001 - a planning failure fails the task
            with bind_correlation_id(correlation_id):
                _logger.error("task_planning_failed", task_id=task_id, error=str(exc))
            await self._fail_task(task_id, f"planning failed: {exc}", checklist=[])
            return await self._outcome(task_id)

        checklist = [
            {"content": describe_step(step), "status": "pending", "reason": None} for step in steps
        ]

        # Without a capability factory an unknown skill name can never run:
        # stop now with the reason, instead of executing a doomed plan and
        # re-planning into renamed versions of the same missing skill.
        if self._capability_factory is None:
            missing = self._missing_capability(
                steps, visible_skills(self._skills.all_skills(), mode)
            )
            if missing is not None:
                async with self._store.session() as session:
                    stored = await session.get(Task, task_id)
                    assert stored is not None
                    stored.checklist = checklist
                    stored.plan = plan_to_json(steps)
                    stored.status = "failed"
                    stored.result = missing
                    await session.commit()
                await self._publish_state(stored)
                if ledger is not None:
                    ledger.stop(StopCause.NO_CAPABILITY, detail=missing["error"])
                    await self._write_blocker(task_id, ledger)
                with bind_correlation_id(correlation_id):
                    _logger.info("task_no_capability", task_id=task_id, missing=missing["missing"])
                settled = await self._outcome(task_id)
                return AttemptOutcome(
                    status=settled.status,
                    failure_text=settled.failure_text,
                    correlation_id=settled.correlation_id,
                    stalled=True,
                )

        # `compute_levels` is no longer the executor, but it is still
        # the validator: LangGraph would happily build a cyclic graph,
        # and a cycle or an out-of-range dependency must fail clearly
        # before anything runs.
        try:
            compute_levels(steps)
        except ValueError as exc:
            await self._fail_task(task_id, f"invalid plan: {exc}", checklist=checklist)
            return await self._outcome(task_id)

        # `plan_only`: the plan IS the deliverable.
        if not mode.allows_execution:
            async with self._store.session() as session:
                # A distinct name from the `task` created above: this is
                # a re-read that may legitimately be absent, and reusing
                # the name would conflate "the row I just created" with
                # "whatever is in the database now".
                stored = await session.get(Task, task_id)
                assert stored is not None
                stored.checklist = checklist
                stored.plan = plan_to_json(steps)
                stored.status = "completed"
                stored.result = {
                    "mode": mode.value,
                    "summary": (
                        f"Plan-only run: produced a {len(steps)}-step plan; nothing was executed."
                    ),
                    "plan": [
                        {
                            "step": index,
                            "skill": step.skill_name,
                            "args": step.args,
                            "depends_on": step.depends_on,
                        }
                        for index, step in enumerate(steps)
                    ],
                }
                await session.commit()
            await self._publish_state(stored)
            with bind_correlation_id(correlation_id):
                _logger.info("task_plan_only_completed", task_id=task_id, steps=len(steps))
            return await self._outcome(task_id)

        # The harness admits or refuses the plan BEFORE anything runs.
        # A plan identical to one already refuted is a stall - the
        # same skills with the same arguments fail the same way - and
        # running it again would spend real tool calls to learn
        # nothing. `justification` is the computed difference from
        # the last refuted plan; empty on a first attempt.
        attempt_record: Attempt | None = None
        if ledger is not None:
            try:
                justification = ledger.check_retry(steps)
            except RetryRefused as exc:
                ledger.stop(StopCause.STALLED, detail=str(exc))
                with bind_correlation_id(correlation_id):
                    _logger.info(
                        "task_replan_refused_identical_plan",
                        task_id=task_id,
                        matches_attempt=exc.matches_attempt,
                    )
                await self._fail_task(task_id, f"stalled: {exc}", checklist=checklist)
                await self._write_blocker(task_id, ledger)
                settled = await self._outcome(task_id)
                return AttemptOutcome(
                    status=settled.status,
                    failure_text=settled.failure_text,
                    correlation_id=settled.correlation_id,
                    stalled=True,
                )
            attempt_record = ledger.open_attempt(steps, justification=justification)

        async with self._store.session() as session:
            stored = await session.get(Task, task_id)
            assert stored is not None
            stored.checklist = checklist
            stored.plan = plan_to_json(steps)
            stored.status = "running"
            await session.commit()
        await self._publish_state(task)

        context = TaskContext(
            steps=steps,
            principal=principal,
            mode=mode,
            connector=connector,
            connector_name=connector_name,
            attempt=attempt_record,
        )
        self._contexts[task_id] = context

        await self._drive(
            task_id,
            context,
            initial={
                "results": {},
                "step_status": {},
                "known_urls": sorted(extract_urls(intent_text)),
                "errors": [],
            },
        )
        return await self._outcome(task_id)

    async def start_task(
        self,
        intent_text: str,
        *,
        connector_name: str | None = None,
        principal: Principal = SYSTEM_PRINCIPAL,
        mode: ExecutionMode = ExecutionMode.EXECUTE,
        conversation_id: str | None = None,
    ) -> str:
        """Creates a task and drives it to completion (or a pause).

        Unchanged for every existing caller: it is now `create_task`
        followed by `drive_task`, which is exactly what it always did.
        """
        task_id = await self.create_task(
            intent_text,
            connector_name=connector_name,
            principal=principal,
            mode=mode,
            conversation_id=conversation_id,
        )
        await self.drive_task(task_id, principal=principal)
        return task_id

    async def _drive(self, task_id: str, context: TaskContext, *, initial: Any) -> None:
        """Runs (or resumes) the task graph and settles the final state."""
        saver = self._checkpointer
        if isinstance(saver, PraxisCheckpointSaver):
            saver = saver.for_tenant(context.principal.tenant_id)

        graph = build_task_graph(
            context.steps, self._make_step_runner(task_id, context), checkpointer=saver
        )
        config = {
            "configurable": {"thread_id": task_id},
            # One superstep per step is the theoretical worst case
            # (a fully sequential plan); +5 covers LangGraph's own
            # bookkeeping passes.
            "recursion_limit": max(10, len(context.steps) + 5),
        }

        async with self._store.session() as session:
            task = await session.get(Task, task_id)
            correlation_id = task.correlation_id if task else task_id

        with bind_correlation_id(correlation_id):
            with start_span("orchestrator.advance", task_id=task_id):
                final = await graph.ainvoke(initial, config)

            # A pending interrupt means the graph paused for approval;
            # the task row already says `awaiting_approval`.
            if "__interrupt__" in final:
                _logger.info("task_advance_stopped", task_id=task_id, outcome="paused")
                return

            if context.cancelled:
                _logger.info("task_advance_stopped", task_id=task_id, outcome="cancelled")
                self._contexts.pop(task_id, None)
                return

            await self._settle(task_id, context, final)

    async def _settle(self, task_id: str, context: TaskContext, final: dict[str, Any]) -> None:
        """Writes the terminal task state from the graph's final state.

        Two things happen here that did not before. The completion
        gate judges an error-free run before it is called completed -
        "every step ran" and "the question was answered" are
        different claims, and a refuted gate is a failure the harness
        re-plans from. And every step becomes a claim in the ledger
        with a verdict its own outcome decided.
        """
        results = dict(final.get("results", {}))
        errors = list(final.get("errors", []))
        step_status = {
            int(index): str(state) for index, state in dict(final.get("step_status", {})).items()
        }
        async with self._store.session() as session:
            task = await session.get(Task, task_id)
            assert task is not None
            checklist = [dict(item) for item in task.checklist]
            intent_text = task.intent_text
            stored_ledger = task.ledger

        # In memory while `drive_task` is running this task. Absent
        # when a task paused for approval is being resumed - `drive_task`
        # returned at the pause and dropped it - so the persisted copy
        # is rehydrated rather than replaced: building a fresh ledger
        # here would overwrite the attempts recorded before the pause.
        resumed = task_id not in self._ledgers
        ledger = self._ledgers.get(task_id) or Ledger.from_dict(stored_ledger, task_id)

        # The gate may call a model, so it runs outside any session.
        verification: dict[str, Any] | None = None
        if not errors:
            gate = await self._gate.verify(
                task_id=task_id,
                intent=intent_text,
                steps=context.steps,
                results=results,
                errors=errors,
            )
            verification = gate.to_dict()
            ledger.verification = verification
            if not gate.accepted:
                errors.append(f"completion check refuted the result: {gate.reason}")

        if context.attempt is not None:
            ledger.record_outcome(
                context.attempt,
                status="failed" if errors else "completed",
                step_status=step_status,
                results=results,
                errors=errors,
            )

        async with self._store.session() as session:
            task = await session.get(Task, task_id)
            assert task is not None

            if errors:
                task.status = "failed"
                task.result = {
                    **self._build_result(context.steps, results, checklist),
                    "error": errors[0] if len(errors) == 1 else "one or more steps failed",
                    "errors": errors,
                }
            else:
                task.status = "completed"
                task.result = self._build_result(context.steps, results, checklist)
            if verification is not None:
                task.result = {**task.result, "verification": verification}
            if resumed:
                # No drive loop is running to set the stop cause for a
                # resumed task; a clean settle reached its goal. A
                # failed one is left without a cause deliberately -
                # it was not stalled or exhausted, it was resumed once
                # and failed, and the errors say why.
                ledger.stop_cause = StopCause.GOAL_REACHED if not errors else None
            task.ledger = ledger.to_dict()
            task.pending_input = None
            await session.commit()

        await self._publish_state(task)
        _logger.info(
            "task_completed" if not errors else "task_failed",
            task_id=task_id,
            steps=len(context.steps),
        )
        await self._record_episode(task, context, errors)
        # Terminal: nothing left to resume. The checkpoints are kept
        # anyway when history retention is on, because that is what
        # makes `replay_history` a post-hoc debugging tool rather than
        # one that only works while a task is still running.
        await self._release_thread(task_id)

    async def cancel_task(self, task_id: str, *, principal: Principal = SYSTEM_PRINCIPAL) -> bool:
        """Cancels a running or paused task.

        Returns True when this call performed the cancellation, False
        when the task was already terminal (idempotent). Cooperative:
        the flag is checked at the start of each step, so no step is
        killed mid-write.
        """
        async with self._store.session() as session:
            task = await session.get(Task, task_id)
            if task is None:
                raise KeyError(f"no task with id '{task_id}'")
            if task.status in TERMINAL_STATUSES:
                return False

            context = self._contexts.get(task_id)
            if context is not None:
                context.cancelled = True

            checklist = [dict(item) for item in task.checklist]
            for index, item in enumerate(checklist):
                if item["status"] in ("pending", "awaiting_approval", "in_progress"):
                    checklist[index] = {
                        **item,
                        "status": "skipped",
                        "reason": f"task cancelled by {principal.describe()}",
                    }
            task.checklist = checklist
            task.status = "cancelled"
            task.pending_input = None
            task.result = {
                "summary": "Task cancelled.",
                "cancelled_by": principal.describe(),
                "error": "task was cancelled",
            }
            await session.commit()
            correlation_id = task.correlation_id

        await self._publish_state(task)
        await self._audit.record(
            principal=principal,
            action="task:cancel",
            resource_type="task",
            resource_id=task_id,
            detail={"previous_status": "running"},
            correlation_id=correlation_id,
        )
        with bind_correlation_id(correlation_id):
            _logger.info("task_cancelled", task_id=task_id, by=principal.describe())

        await self._release_thread(task_id)
        # A step handed to a Code session keeps working (and asking) until told to stop.
        with contextlib.suppress(Exception):
            from praxis.runtime.server import handoff

            handoff.cancel(task_id)
        return True

    async def replay_history(self, task_id: str) -> list[dict[str, Any]]:
        """Every checkpointed state for a task, newest first.

        The brief's *"replay/debug mode"*: it reconstructs what the
        task's execution looked like at each superstep, which is what
        makes a run debuggable after the fact. Distinct from
        re-executing it - nothing here has side effects.
        """
        async with self._store.session() as session:
            task = await session.get(Task, task_id)
        if task is None:
            raise KeyError(f"no task with id '{task_id}'")

        context = self._contexts.get(task_id) or await self._rebuild_context(task)
        if context is None:
            return []

        saver = self._checkpointer
        if isinstance(saver, PraxisCheckpointSaver):
            saver = saver.for_tenant(task.tenant_id)
        graph = build_task_graph(
            context.steps, self._make_step_runner(task_id, context), checkpointer=saver
        )

        history: list[dict[str, Any]] = []
        async for snapshot in graph.aget_state_history({"configurable": {"thread_id": task_id}}):
            history.append(
                {
                    "step": snapshot.metadata.get("step") if snapshot.metadata else None,
                    "next": list(snapshot.next),
                    "completed_steps": sorted(snapshot.values.get("results", {})),
                    "step_status": snapshot.values.get("step_status", {}),
                    "errors": snapshot.values.get("errors", []),
                }
            )
        return history
