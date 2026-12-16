"""The approval gate: pausing a mutating step, waiting for a decision, and resuming (in this
process or another) from the durable plan and checkpoint.

A mixin of `Orchestrator`: it relies on the state that `Orchestrator.__init__` sets up.
"""

from __future__ import annotations

import contextlib
from typing import Any

import structlog
from langgraph.types import Command, interrupt
from sqlalchemy import select

from praxis.capabilities.execution_mode import (
    ExecutionMode,
)
from praxis.capabilities.publication import SkillStatus
from praxis.capabilities.skill import Skill
from praxis.config import Settings
from praxis.core.execution_graph import PlanStep
from praxis.orchestration.checkpoint import PraxisCheckpointSaver
from praxis.orchestration.graph_engine import build_task_graph
from praxis.orchestration.risk_policy import PendingInput
from praxis.orchestration.state import TaskContext, plan_from_json
from praxis.persistence.models import SkillRecord, Task
from praxis.security.approval import (
    ApprovalRequest,
    create_pending_approval,
    decide_approval,
    verify_approval_binding,
)
from praxis.security.policy import Permission, policy_engine
from praxis.security.principal import SYSTEM_PRINCIPAL, Principal

_logger = structlog.get_logger(__name__)


def authorize_skill_approver(
    principal: Principal, skill: Skill | None, *, task_id: str, tenant_id: str
) -> None:
    """Raises unless `principal` holds the extra permission `skill` asks of its approver.

    `task:approve` lets a person approve a step; some steps hand out more than that.
    Approving `run_in_code_session` starts a local shell session, which only someone
    with `code:execute` may do - without this check an operator could reach the
    admin-only Code runtime by approving a task step.
    """
    needed = getattr(skill, "approver_permission", None) if skill is not None else None
    if not needed:
        return
    policy_engine.authorize(
        principal,
        Permission(needed),
        resource_type="task",
        resource_id=task_id,
        resource_tenant_id=tenant_id,
    )


class ApprovalMixin:
    @property
    def _approval_ttl(self) -> int:
        if self._approval_ttl_seconds is not None:
            return self._approval_ttl_seconds
        try:
            return Settings().approval_ttl_seconds
        except Exception:  # noqa: BLE001 - an unconfigured env must not break a pause
            return 3600

    async def _approval_gate_blocks(self, skill_name: str, context: TaskContext) -> str | None:
        """Why this skill may not run, or `None` if it may.

        Only *synthesized* skills are gated. A hand-written skill is
        already in version control and was reviewed by whoever merged
        it; requiring a second approval at runtime would add ceremony
        without adding scrutiny. The gate exists for code an LLM wrote
        minutes ago, which nobody has read.
        """
        async with self._store.session() as session:
            # Deliberately queried across ALL tenants first. The
            # executable skill registry is keyed by name alone, so a
            # skill another tenant synthesized is reachable by name from
            # here; scoping this lookup to the caller's tenant meant
            # "no row for me" was read as "not synthesized at all" and
            # the gate allowed it.
            everywhere = (
                (await session.execute(select(SkillRecord).where(SkillRecord.name == skill_name)))
                .scalars()
                .all()
            )

        synthesized = [row for row in everywhere if row.synthesized]
        if not synthesized:
            # Genuinely hand-written: in version control, reviewed on
            # merge, and not this gate's business.
            return None

        mine = [row for row in synthesized if row.tenant_id == context.principal.tenant_id]
        if not mine:
            # Synthesized, but not for this tenant. Fail closed: an
            # approval is a statement about one tenant's own generated
            # code, and it does not carry across to anyone else.
            return (
                f"skill '{skill_name}' was synthesized for another tenant and is not "
                f"approved for use in this one; it must be synthesized and approved "
                f"here before it can run"
            )
        synthesized = mine

        if any(SkillStatus(row.status).is_callable for row in synthesized):
            return None

        statuses = sorted({row.status for row in synthesized})
        return (
            f"skill '{skill_name}' was synthesized but is not approved for execution "
            f"(status: {', '.join(statuses)}); a principal with 'skill:approve' must "
            "approve it first"
        )

    async def _await_approval(
        self,
        task_id: str,
        context: TaskContext,
        index: int,
        step: PlanStep,
        resolved_args: dict[str, Any],
    ) -> bool:
        """Records the pending approval, pauses, and verifies on resume.

        The whole approval lifecycle lives in one function because
        LangGraph replays this node from its start on resume: the
        arguments are recomputed from checkpointed upstream results
        rather than stashed, and the hash check then proves they are
        the same ones the operator actually saw.
        """
        pending = PendingInput(
            kind="approval",
            detail=(
                f"approve mutating skill '{step.skill_name}' "
                f"(step {index}) with args {resolved_args}?"
            ),
        )

        # Idempotent by construction (`idempotency_key`), which matters
        # precisely because this runs again on every replay.
        task = None
        async with self._store.session() as session:
            record = await create_pending_approval(
                session,
                request=ApprovalRequest(
                    task_id=task_id,
                    step_index=index,
                    skill_name=step.skill_name,
                    args=resolved_args,
                ),
                tenant_id=context.principal.tenant_id,
                ttl_seconds=self._approval_ttl,
            )
            # A replay of a step whose decision is already recorded - LangGraph re-runs
            # every paused node from its start on resume - must not re-mark the task as
            # waiting: that rewrote `pending_input` over another paused step's card, and
            # left a long-running step (a Code hand-off) showing "Waiting for your
            # approval" while it ran.
            decided = getattr(record, "decided_at", None) is not None
            if not decided:
                task = await session.get(Task, task_id)
                if task is not None:
                    checklist = [dict(item) for item in task.checklist]
                    if index < len(checklist):
                        checklist[index] = {**checklist[index], "status": "awaiting_approval"}
                        task.checklist = checklist
                    task.status = "awaiting_approval"
                    # The step travels with the card, so approving acts on the step
                    # the person is looking at (`_approval_target`).
                    task.pending_input = {**pending.to_dict(), "step_index": index}
            await session.commit()
        if task is not None:
            await self._publish_state(task)

        if decided:
            # The decision is the durable, identity-bound record for exactly these
            # arguments (the action hash is part of its key), not the resume payload.
            approved = bool(record.approved)
        else:
            # Pauses the graph here. On resume this whole function runs
            # again and `interrupt` returns the resume payload instead.
            #
            # `step_index` travels in the payload so `resume_after_approval`
            # can resume THIS interrupt specifically. That matters when two
            # mutating steps pause in the same superstep: approving one
            # must not blanket-approve the other, because each mutating
            # action needs its own human decision.
            decision = interrupt({**pending.to_dict(), "step_index": index})
            approved = (
                bool(decision.get("approved")) if isinstance(decision, dict) else bool(decision)
            )
            await self._clear_waiting(task_id, index)

        if approved:
            # Re-verify at resume time (Prompt §8: "Recheck
            # authorization when a paused or scheduled task resumes").
            # A mismatch means the plan's arguments drifted from the
            # ones a human approved, and is a hard refusal.
            async with self._store.session() as session:
                await verify_approval_binding(
                    session,
                    task_id=task_id,
                    step_index=index,
                    skill_name=step.skill_name,
                    args=resolved_args,
                )
        return approved

    async def _rebuild_context(self, task: Task) -> TaskContext | None:
        """Reconstructs run context for a task this process never started.

        The plan comes from the durable `tasks.plan` column; the
        connector is re-resolved **by name** rather than deserialized,
        because a live connection cannot be serialized and restoring a
        dead one would be worse than re-resolving. A connector that no
        longer exists yields `None`, so the resume fails clearly rather
        than proceeding against something that is gone.
        """
        steps = plan_from_json(task.plan or [])
        if not steps:
            return None

        try:
            mode = ExecutionMode(task.mode)
        except ValueError:  # pragma: no cover - defensive
            mode = ExecutionMode.EXECUTE

        return TaskContext(
            steps=steps,
            principal=Principal(
                tenant_id=task.tenant_id,
                user_id=task.created_by_user_id,
                roles=("system",),
                is_system=True,
            ),
            mode=mode,
        )

    async def resume_after_approval(
        self, task_id: str, approved: bool, *, principal: Principal = SYSTEM_PRINCIPAL
    ) -> None:
        """Records `principal`'s decision and resumes (or aborts) the task.

        Refused (`ValueError`) while another drive of the same task is in flight
        (`_drive_slot`); checked before the decision is recorded, so a refused click
        decides nothing.
        """
        with self._drive_slot(task_id):
            await self._resume_after_approval(task_id, approved, principal=principal)

    async def _resume_after_approval(
        self, task_id: str, approved: bool, *, principal: Principal
    ) -> None:
        async with self._store.session() as session:
            task = await session.get(Task, task_id)
            if task is None:
                raise KeyError(f"no task with id '{task_id}'")
            if task.status != "awaiting_approval":
                raise ValueError(
                    f"task '{task_id}' is not awaiting approval (status: '{task.status}')"
                )
            step_index = self._approval_target(task)

            # Authorization is rechecked HERE, at the point of action,
            # not only at the HTTP boundary (brief §8: "Recheck
            # authorization when a paused or scheduled task resumes").
            #
            # The API route already requires `task:approve`, but this
            # method is also reachable from the CLI and the schedule
            # runner, and it is this method that actually performs the
            # mutation. Same two-layer posture as execution modes: the
            # outer layer keeps the action out of reach, the inner one
            # refuses it anyway. `decide_approval` below binds tenant,
            # arguments, expiry and idempotency - but it does not
            # establish that the approver holds the permission at all.
            try:
                policy_engine.authorize(
                    principal,
                    Permission.TASK_APPROVE,
                    resource_type="task",
                    resource_id=task_id,
                    resource_tenant_id=task.tenant_id,
                )
                # Only an approval needs it: denying a step grants nothing.
                if approved:
                    authorize_skill_approver(
                        principal,
                        self._paused_skill(task, step_index),
                        task_id=task_id,
                        tenant_id=task.tenant_id,
                    )
            except PermissionError as exc:
                await self._audit.record(
                    principal=principal,
                    action="task:approve",
                    resource_type="task",
                    resource_id=task_id,
                    decision="denied",
                    reason=str(exc),
                    detail={"step": step_index},
                    correlation_id=task.correlation_id,
                )
                raise

            # Identity-bound, expiring, idempotent. A replayed call
            # resolves to the same record rather than re-authorizing.
            approval = await decide_approval(
                session,
                task_id=task_id,
                step_index=step_index,
                approved=approved,
                principal=principal,
            )
            task.pending_input = None
            task.status = "running"
            await session.commit()
            correlation_id = task.correlation_id

        await self._publish_state(task)
        await self._audit.record(
            principal=principal,
            action="task:approve",
            resource_type="task",
            resource_id=task_id,
            decision="allowed" if approved else "denied",
            reason=f"operator {'approved' if approved else 'rejected'} step {step_index}",
            detail={
                "step": step_index,
                "approval_id": approval.id,
                "action_hash": approval.action_hash,
            },
            correlation_id=correlation_id,
        )

        context = self._contexts.get(task_id)
        if context is None:
            # A different process (or a restarted one) - rebuild from
            # the durable plan; LangGraph's checkpoint supplies how far
            # the task got.
            async with self._store.session() as session:
                task = await session.get(Task, task_id)
            context = await self._rebuild_context(task) if task else None
            if context is None:
                raise ValueError(
                    f"task '{task_id}' is awaiting approval but its plan could not be "
                    "recovered; it cannot be resumed here"
                )
            self._contexts[task_id] = context

        # Resume THIS step's interrupt only. With several mutating
        # steps paused in the same superstep, a blanket resume would
        # authorize actions no one approved - so the decision is
        # addressed to one interrupt id.
        resume_payload = await self._resume_payload(task_id, context, step_index, approved)
        await self._drive(task_id, context, initial=Command(resume=resume_payload))

    async def _resume_payload(
        self, task_id: str, context: TaskContext, step_index: int, approved: bool
    ) -> Any:
        """Builds the `Command(resume=...)` payload for one step.

        Returns an `{interrupt_id: decision}` map when the matching
        pending interrupt can be identified, and a bare decision when
        there is only one - LangGraph accepts both, and the bare form
        keeps the common single-pause case simple.
        """
        decision = {"approved": approved}
        saver = self._checkpointer
        if isinstance(saver, PraxisCheckpointSaver):
            saver = saver.for_tenant(context.principal.tenant_id)
        graph = build_task_graph(
            context.steps, self._make_step_runner(task_id, context), checkpointer=saver
        )
        snapshot = await graph.aget_state({"configurable": {"thread_id": task_id}})
        pending = list(getattr(snapshot, "interrupts", ()) or ())

        if len(pending) <= 1:
            return decision

        for item in pending:
            value = item.value if isinstance(item.value, dict) else {}
            if value.get("step_index") == step_index:
                return {item.id: decision}
        return decision

    def _paused_skill(self, task: Task, step_index: int) -> Skill | None:
        """The registered skill the paused step calls, or None if it has none."""
        plan = task.plan or []
        if step_index >= len(plan):
            return None
        try:
            return self._skills.get_skill(str(plan[step_index].get("skill_name")))
        except KeyError:
            return None

    async def _clear_waiting(self, task_id: str, index: int) -> None:
        """Marks step `index` as no longer waiting once its decision arrived.

        The task reads `running` again unless another step still waits on its own
        decision, in which case that step's card stays up.
        """
        async with self._store.session() as session:
            task = await session.get(Task, task_id)
            if task is None:
                return
            checklist = [dict(item) for item in task.checklist]
            if index < len(checklist) and checklist[index].get("status") == "awaiting_approval":
                checklist[index] = {**checklist[index], "status": "pending"}
                task.checklist = checklist
            others_waiting = any(item.get("status") == "awaiting_approval" for item in checklist)
            if task.status == "awaiting_approval" and not others_waiting:
                task.status = "running"
                task.pending_input = None
            await session.commit()
        await self._publish_state(task)

    @staticmethod
    def _approval_target(task: Task) -> int:
        """The step an approval decides: the one its card shows, while that step waits."""
        shown = (task.pending_input or {}).get("step_index")
        checklist = task.checklist or []
        if (
            isinstance(shown, int)
            and 0 <= shown < len(checklist)
            and checklist[shown].get("status") == "awaiting_approval"
        ):
            return shown
        return ApprovalMixin._paused_index(task)

    @contextlib.contextmanager
    def _drive_slot(self, task_id: str):
        """One drive of a task at a time, in this process.

        Two concurrent resumes of one task's graph each come back "paused" on the
        other's interrupt, and neither settles the task, which then stays `running`
        forever. A Code hand-off step keeps its drive open for minutes, so a second
        approval during it is a realistic click, and it is refused instead.
        """
        driving = self.__dict__.setdefault("_driving_tasks", set())
        if task_id in driving:
            raise ValueError(
                f"another step of task '{task_id}' is still running; approve this one "
                "when it finishes"
            )
        driving.add(task_id)
        try:
            yield
        finally:
            driving.discard(task_id)

    @staticmethod
    def _paused_index(task: Task) -> int:
        """Which step the task is paused on, read from the checklist."""
        for index, item in enumerate(task.checklist or []):
            if item.get("status") == "awaiting_approval":
                return index
        return 0
