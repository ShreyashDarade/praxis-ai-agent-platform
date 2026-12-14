"""Episodic memory: recalling how similar past tasks went, and recording this one.

A mixin of `Orchestrator`: it relies on the state that `Orchestrator.__init__` sets up.
"""

from __future__ import annotations

import structlog

from praxis.memory.memory_types import MemoryKind, MemoryScope, MemoryStore
from praxis.orchestration.state import NEWLINE, TaskContext
from praxis.persistence.models import Task
from praxis.security.principal import Principal

_logger = structlog.get_logger(__name__)


class EpisodicMemoryMixin:
    async def _recall_episodes(
        self, intent_text: str, principal: Principal, *, limit: int = 5
    ) -> str:
        """What this deployment already knows about answering this intent.

        Matched on the intent itself, which is how
        `MemoryStore.record_episode` keys an episode - so this returns
        the previous runs of *this* question, including superseded
        ones, newest first. That is a narrower claim than "similar
        intents": matching similar-but-different wording would need
        embeddings, and a near-miss presented as precedent is worse
        than no precedent at all.

        Scoped to the running principal, so one tenant never sees
        another's history.

        Never raises. Recall is an enrichment to planning; a task must
        not fail because its own history could not be read.
        """
        try:
            memories = MemoryStore(self._store)
            episodes = await memories.history(
                scope=MemoryScope(tenant_id=principal.tenant_id, user_id=principal.user_id),
                kind=MemoryKind.EPISODIC,
                key=f"episode:{intent_text[:180]}",
            )
        except Exception as exc:  # noqa: BLE001 - see docstring
            _logger.warning("episode_recall_failed", error=str(exc))
            return ""

        if not episodes:
            return ""

        lines: list[str] = []
        for episode in episodes[:limit]:
            value = episode.value if isinstance(episode.value, dict) else {}
            detail = episode.detail if isinstance(episode.detail, dict) else {}
            skills = detail.get("skills") or []
            lines.append(
                f"- [{value.get('outcome', 'unknown')}] {value.get('summary', '')}"
                + (f" (skills used: {', '.join(map(str, skills))})" if skills else "")
            )
            for dead_end in (detail.get("refuted_approaches") or [])[:3]:
                lines.append(
                    f"    refuted then: {dead_end.get('skill') or 'whole plan'} - "
                    f"{str(dead_end.get('reason', ''))[:140]}"
                )
        _logger.info("episodes_recalled", count=len(lines))
        return NEWLINE.join(lines)

    async def _record_episode(self, task: Task, context: TaskContext, errors: list[str]) -> None:
        """Writes what happened on this task into episodic memory.

        Keyed by intent rather than task id (see
        `MemoryStore.record_episode`), because the question a later task
        asks is "what happened last time we were asked something like
        this", not "what happened in task 9f3a".

        Scoped to the principal who ran it, so one tenant's history is
        never another's - the scope becomes SQL predicates rather than a
        post-filter.

        Never raises: memory is an enrichment, and a task that genuinely
        completed must not be reported as failed because recording its
        history did not work.
        """
        principal = context.principal
        try:
            memories = MemoryStore(self._store)
            episode = await memories.record_episode(
                scope=MemoryScope(
                    tenant_id=principal.tenant_id,
                    user_id=principal.user_id,
                ),
                task_id=task.id,
                intent=task.intent_text,
                outcome="failed" if errors else "completed",
                summary=(
                    f"{len(context.steps)} step(s); "
                    + (f"failed: {errors[0]}" if errors else "completed successfully")
                )[:2000],
                detail={
                    "steps": len(context.steps),
                    "skills": [step.skill_name for step in context.steps],
                    "mode": context.mode.value,
                    # What this run learned NOT to do, so a later run
                    # of the same intent starts past the dead ends.
                    "refuted_approaches": (
                        self._ledgers[task.id].refuted_approaches()
                        if task.id in self._ledgers
                        else []
                    ),
                    "verification": (
                        self._ledgers[task.id].verification if task.id in self._ledgers else None
                    ),
                },
            )
            _logger.debug("episode_recorded", task_id=task.id, memory_id=episode.entry_id)
        except Exception as exc:  # noqa: BLE001 - see docstring
            _logger.warning("episode_record_failed", task_id=task.id, error=str(exc))
