"""Running individual plan steps: the step runner, in-flight settling, and synthesizing a
capability when no skill fits.

A mixin of `Orchestrator`: it relies on the state that `Orchestrator.__init__` sets up.
"""

from __future__ import annotations

import asyncio
from typing import Any

import structlog
from sqlalchemy import select

from praxis.capabilities.execution_mode import (
    MutationNotPermittedError,
)
from praxis.capabilities.publication import SkillStatus
from praxis.capabilities.registry import is_reserved_skill_name
from praxis.capabilities.skill import Skill
from praxis.core.exceptions import (
    SandboxViolationError,
    SkillPendingApprovalError,
    SynthesisValidationError,
)
from praxis.core.execution_graph import PlanStep, resolve_args
from praxis.observability.tracing import start_span
from praxis.orchestration.risk_policy import should_pause_for_approval
from praxis.orchestration.state import (
    TaskContext,
    expected_output_keys,
    extract_urls,
    tool_result_cache_key,
)
from praxis.persistence.models import SkillRecord
from praxis.safety.output_validation import validate_skill_output

_logger = structlog.get_logger(__name__)


class StepExecutionMixin:
    @staticmethod
    def _settle_in_flight(
        context: TaskContext,
        cache_key: str | None,
        *,
        result: Any = None,
        error: BaseException | None = None,
    ) -> None:
        """Resolves (and clears) the in-flight future for `cache_key`.

        Always called on both the success and failure paths: a future
        left unresolved would hang every concurrent step waiting on
        the same call, turning a deduplication optimization into a
        deadlock.
        """
        if cache_key is None:
            return
        future = context.in_flight.pop(cache_key, None)
        if future is None or future.done():
            return
        if error is not None:
            future.set_exception(error)
        else:
            future.set_result(result)

    def _make_step_runner(self, task_id: str, context: TaskContext):
        """Builds the `StepRunner` closure for one task's graph.

        A closure rather than a method so the non-serializable context
        (connector, cache, principal) stays out of LangGraph's state
        channel while remaining reachable from every node.
        """

        async def run_step(
            index: int,
            step: PlanStep,
            results: dict[int, Any],
            known_urls: list[str],
        ) -> dict[str, Any]:
            if context.cancelled:
                return {"step_status": {index: "skipped"}}

            resolved_args = resolve_args(step.args, results)

            # --- resolve or synthesize the skill ---------------------- #
            skill: Skill | None
            try:
                skill = self._skills.get_skill(step.skill_name)
            except KeyError:
                if is_reserved_skill_name(step.skill_name):
                    reason = (
                        f"step {index}: '{step.skill_name}' is not available here (the Code "
                        "runtime is not running in this Praxis)"
                    )
                    await self._update_checklist(task_id, index, status="failed", reason=reason)
                    return {"step_status": {index: "failed"}, "errors": [reason]}
                skill, synthesis_error = await self._synthesize_missing_skill(
                    task_id, context, index, step, resolved_args
                )
                if skill is None:
                    # The real sandbox/validation detail is propagated,
                    # not collapsed into a generic "not registered" -
                    # spec §12: a failure is never reduced to a message
                    # that hides why it happened.
                    return {
                        "step_status": {index: "failed"},
                        "errors": [f"step {index}: {synthesis_error}"],
                    }

            # --- the synthesis approval gate -------------------------- #
            # A synthesized skill that has not been approved is
            # refused HERE, at the point of execution. Recording it as
            # `pending_approval` in the catalogue is only bookkeeping;
            # this check is what makes the gate real (Prompt §7:
            # "Generated agents/tools must never be silently
            # trusted").
            blocked = await self._approval_gate_blocks(skill.name, context)
            if blocked is not None:
                await self._update_checklist(task_id, index, status="failed", reason=blocked)
                await self._audit.record(
                    principal=context.principal,
                    action="task:execute_step",
                    resource_type="skill",
                    resource_id=skill.name,
                    decision="denied",
                    reason=blocked,
                    detail={"step": index, "skill": skill.name},
                )
                return {"step_status": {index: "failed"}, "errors": [blocked]}

            # --- execution-mode enforcement, layer 2 ------------------ #
            # A mutating skill that reached this plan despite layer 1 -
            # a freshly *synthesized* one is the real case, since it
            # did not exist when the Planner's visible set was computed.
            if skill.risk == "mutating" and not context.mode.allows_mutation:
                if context.mode.simulates_mutation:
                    simulated = {
                        "simulated": True,
                        "mode": context.mode.value,
                        "would_have_called": {"skill": skill.name, "args": resolved_args},
                        "note": (
                            "dry run: this mutating step was NOT executed; no external "
                            "state was changed"
                        ),
                    }
                    _logger.info(
                        "mutating_step_simulated",
                        skill=skill.name,
                        step=index,
                        task_id=task_id,
                        mode=context.mode.value,
                    )
                    await self._update_checklist(
                        task_id,
                        index,
                        status="completed",
                        reason=f"simulated ({context.mode.value})",
                    )
                    return {"results": {index: simulated}, "step_status": {index: "completed"}}

                error = MutationNotPermittedError(
                    (
                        f"step {index} ('{skill.name}') is a mutating skill, which execution "
                        f"mode '{context.mode.value}' does not permit "
                        f"({context.mode.describe()})"
                    ),
                    mode=context.mode,
                    skill_name=skill.name,
                )
                _logger.warning(
                    "mutating_step_refused",
                    skill=skill.name,
                    step=index,
                    task_id=task_id,
                    mode=context.mode.value,
                )
                await self._audit.record(
                    principal=context.principal,
                    action="task:execute_step",
                    resource_type="task",
                    resource_id=task_id,
                    decision="denied",
                    reason=str(error),
                    detail={"step": index, "skill": skill.name, "mode": context.mode.value},
                )
                await self._update_checklist(task_id, index, status="failed", reason=str(error))
                return {"step_status": {index: "failed"}, "errors": [str(error)]}

            # --- human approval --------------------------------------- #
            if should_pause_for_approval(skill):
                approved = await self._await_approval(task_id, context, index, step, resolved_args)
                if not approved:
                    await self._update_checklist(
                        task_id, index, status="skipped", reason="rejected by operator"
                    )
                    return {
                        "step_status": {index: "skipped"},
                        "errors": [
                            f"step {index} ('{step.skill_name}') was rejected by the operator"
                        ],
                    }

            # --- tool-result cache (read-only calls only) -------------- #
            # Only `read_only` calls are ever cached or deduplicated: a
            # `mutating` call is never assumed idempotent, and each one
            # already pauses for its own individual approval.
            cache_key: str | None = None
            if skill.risk == "read_only":
                cache_key = tool_result_cache_key(skill.name, resolved_args)

                cached = await context.tool_cache.get(cache_key)
                if cached is not None:
                    _logger.info(
                        "tool_result_cache_hit", skill=skill.name, step=index, task_id=task_id
                    )
                    await self._record_skill_used(task_id, skill.name, context.principal.tenant_id)
                    await self._update_checklist(task_id, index, status="completed")
                    return {
                        "results": {index: cached},
                        "step_status": {index: "completed"},
                        "known_urls": sorted(extract_urls(str(cached))),
                    }

                # An identical call already running concurrently: wait
                # for its result rather than issuing a second one.
                pending = context.in_flight.get(cache_key)
                if pending is not None:
                    _logger.info(
                        "tool_result_in_flight_join",
                        skill=skill.name,
                        step=index,
                        task_id=task_id,
                    )
                    try:
                        shared = await pending
                    except Exception as exc:  # noqa: BLE001 - mirrors the runner's own failure
                        await self._update_checklist(
                            task_id, index, status="failed", reason=str(exc)
                        )
                        return {
                            "step_status": {index: "failed"},
                            "errors": [
                                f"step {index} ('{skill.name}') failed: a concurrent "
                                f"identical call failed: {exc}"
                            ],
                        }
                    await self._record_skill_used(task_id, skill.name, context.principal.tenant_id)
                    await self._update_checklist(task_id, index, status="completed")
                    return {
                        "results": {index: shared},
                        "step_status": {index: "completed"},
                        "known_urls": sorted(extract_urls(str(shared))),
                    }

                context.in_flight[cache_key] = asyncio.get_running_loop().create_future()

            # --- execute ----------------------------------------------- #
            await self._update_checklist(task_id, index, status="in_progress")
            _logger.info("skill_execution_started", skill=skill.name, step=index, task_id=task_id)
            try:
                with start_span("skill.execute", skill=skill.name, step=index):
                    output = await skill.run(
                        **resolved_args,
                        known_urls=set(known_urls),
                        tenant_id=context.principal.tenant_id,
                        # Every `Skill.run` takes `**kwargs`, so this is
                        # additive. `delegate_to_specialist` needs it to
                        # anchor its delegation tree to the parent task,
                        # which is what makes depth and fan-out limits
                        # count the whole tree rather than one step.
                        task_id=task_id,
                    )
                output = validate_skill_output(skill.name, skill.outputs, output)
            except Exception as exc:  # noqa: BLE001 - a step's failure, not swallowed (spec §12)
                _logger.error(
                    "skill_execution_failed",
                    skill=skill.name,
                    step=index,
                    task_id=task_id,
                    error=str(exc),
                )
                # Anything awaiting this exact call must fail too,
                # rather than hanging on a future nobody will resolve.
                self._settle_in_flight(context, cache_key, error=exc)
                await self._update_checklist(task_id, index, status="failed", reason=str(exc))
                return {
                    "step_status": {index: "failed"},
                    "errors": [f"step {index} ('{skill.name}') failed: {exc}"],
                }

            _logger.info("skill_execution_completed", skill=skill.name, step=index, task_id=task_id)
            if cache_key is not None:
                await context.tool_cache.set(cache_key, output)
                self._settle_in_flight(context, cache_key, result=output)
            await self._record_skill_used(task_id, skill.name, context.principal.tenant_id)
            await self._update_checklist(task_id, index, status="completed")

            return {
                "results": {index: output},
                "step_status": {index: "completed"},
                "known_urls": sorted(extract_urls(str(output))),
            }

        return run_step

    async def _pending_capability_status(self, skill_name: str, context: TaskContext) -> str | None:
        """Why an unregistered skill is unavailable, when the catalogue knows.

        Returns a message for a skill that was synthesized for this
        tenant but has not been approved, and `None` when the catalogue
        has nothing to say - in which case the caller's ordinary
        "not registered" handling is the right answer.
        """
        async with self._store.session() as session:
            rows = (
                (
                    await session.execute(
                        select(SkillRecord).where(
                            SkillRecord.tenant_id == context.principal.tenant_id,
                            SkillRecord.name == skill_name,
                            SkillRecord.synthesized.is_(True),
                        )
                    )
                )
                .scalars()
                .all()
            )
        if not rows or any(SkillStatus(row.status).is_callable for row in rows):
            return None
        statuses = sorted({row.status for row in rows})
        return (
            f"skill '{skill_name}' was synthesized but is not approved for execution "
            f"(status: {', '.join(statuses)}); its code is quarantined outside the "
            f"importable package until a principal with 'skill:approve' publishes it"
        )

    async def _synthesize_missing_skill(
        self,
        task_id: str,
        context: TaskContext,
        index: int,
        step: PlanStep,
        resolved_args: dict[str, Any],
    ) -> tuple[Skill | None, str]:
        """Synthesizes a skill the plan named but nothing provides.

        Returns `(skill, "")` on success, or `(None, reason)` carrying
        the *real* failure detail - the sandbox's own output, not a
        generic message - so the caller can surface it on the task
        rather than only in the checklist.
        """
        # A quarantined capability is not in the registry at all, so
        # "not registered" is technically true and operationally
        # useless: it sends someone hunting for a missing skill when
        # the skill exists and is waiting in the approval queue. The
        # catalogue knows the difference, so ask it before reporting.
        pending_status = await self._pending_capability_status(step.skill_name, context)
        if pending_status is not None:
            return None, pending_status

        if self._capability_factory is None:
            message = f"no skill named '{step.skill_name}' is registered"
            _logger.warning("skill_not_registered_no_factory", skill=step.skill_name, step=index)
            await self._update_checklist(task_id, index, status="skipped", reason=message)
            return None, message

        need_description = (
            f"A running plan needs a skill named '{step.skill_name}', to be called with "
            f"keyword arguments {resolved_args!r} - no such skill is registered yet. "
            "Synthesize a skill that fulfills this need, accepting exactly those keyword "
            "argument names."
        )
        expected_keys = expected_output_keys(context.steps, index)
        if expected_keys:
            plural = len(expected_keys) != 1
            need_description += (
                f"\n\nA later step in this same plan will read this skill's result using "
                f'the key(s) {sorted(expected_keys)!r} (as "$<this step\'s index>.<key>") - '
                f"your declared `outputs` MUST include exactly "
                f"{'those keys' if plural else 'that key'}, and `run()` must return a dict "
                f"containing {'them' if plural else 'it'}."
            )

        _logger.info(
            "capability_synthesis_triggered", skill=step.skill_name, step=index, task_id=task_id
        )
        try:
            skill = await self._capability_factory.synthesize(
                need_description=need_description,
                connector=context.connector,
                task_id=task_id,
                # Without this the generated skill's catalogue row
                # defaulted to the default tenant, and the approval
                # gate - which filters by the caller's tenant - then
                # found nothing and allowed it for everyone else.
                principal=context.principal,
            )
            return skill, ""
        except SkillPendingApprovalError as exc:
            # Not a failure of the code - it passed its sandbox
            # self-test. It is quarantined awaiting review, and
            # saying so is what tells an operator to go to the
            # approval queue rather than hunt for a bug.
            _logger.info(
                "capability_pending_approval",
                skill=exc.skill_name,
                code_hash=exc.code_hash,
                task_id=task_id,
            )
            return None, str(exc)
        except (SynthesisValidationError, SandboxViolationError) as exc:
            failure = (
                f"no skill named '{step.skill_name}' is registered; capability synthesis "
                f"also failed: {exc}"
            )
            _logger.error(
                "capability_synthesis_failed",
                skill=step.skill_name,
                step=index,
                task_id=task_id,
                error=str(exc),
            )
            await self._update_checklist(task_id, index, status="failed", reason=failure)
            return None, failure
