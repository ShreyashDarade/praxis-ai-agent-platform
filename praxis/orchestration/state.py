"""Types and helpers the orchestrator modules share: run context, attempt outcome, plan
(de)serialization.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Any, Protocol

from praxis.cache.memory_cache import InMemoryCache
from praxis.capabilities.execution_mode import (
    ExecutionMode,
)
from praxis.capabilities.skill import Skill
from praxis.core.execution_graph import PlanStep
from praxis.core.interfaces import Connector
from praxis.orchestration.harness import Attempt
from praxis.security.principal import SYSTEM_PRINCIPAL, Principal

# Phase 9 (spec §6.1's "prior-context-only fetch"): the Orchestrator is
# the one place that decides which URLs are legitimate fetch targets for
# `web_read`/`web_crawl` - never the skill/connector itself, and never
# an LLM's own freshly-generated output. Deliberately permissive
# matching is safe here specifically because every candidate this ever
# runs against already qualifies as "prior context" by definition.
URL_RE = re.compile(r"https?://[^\s<>\"')\]]+")


# A task in one of these will never transition again.
TERMINAL_STATUSES = frozenset({"completed", "failed", "cancelled"})


# Spelled out because the failure summary below is assembled from
# several pieces and reads more clearly joined than embedded.
NEWLINE = chr(10)


def extract_urls(text: str) -> set[str]:
    return {match.rstrip(".,;:!?)]}'\"") for match in URL_RE.findall(text)}


class SkillRegistryLike(Protocol):
    """What the Orchestrator needs from a skill registry - satisfied by
    the `praxis.capabilities.registry` module itself, or any stand-in
    exposing the same two functions in a test."""

    def get_skill(self, name: str) -> Skill: ...

    def all_skills(self) -> list[Skill]: ...


class CapabilityFactoryLike(Protocol):
    """What the Orchestrator needs from a Capability Factory."""

    async def synthesize(
        self,
        need_description: str,
        *,
        connector: Any | None = None,
        task_id: str | None = None,
        principal: Principal | None = None,
    ) -> Skill: ...


class ConnectorRegistryLike(Protocol):
    """What the Orchestrator needs from a connector registry."""

    def get(self, name: str) -> Connector: ...


@dataclass
class TaskContext:
    """Per-run context that is NOT part of the graph's state.

    Everything here is either non-serializable (a live `Connector`, a
    cache) or a runtime-only concern (cancellation). The graph's own
    state channel carries only JSON-ish data, which is what keeps a
    checkpoint restorable - live objects are re-resolved by name
    instead (see `_rebuild_context`).
    """

    steps: list[PlanStep]
    principal: Principal = SYSTEM_PRINCIPAL
    mode: ExecutionMode = ExecutionMode.EXECUTE
    connector: Connector | None = None
    connector_name: str | None = None
    # Spec §11's tool-result cache: one task's lifetime, so a fresh
    # instance per run means it can never leak across tasks.
    tool_cache: InMemoryCache = field(default_factory=InMemoryCache)
    # In-flight deduplication for identical read-only calls.
    #
    # The cache alone dedupes *sequential* repeats, but LangGraph runs
    # independent steps concurrently, so two steps naming the same
    # skill+args start together and both miss the cache. The first to
    # arrive registers a future here; the others await it instead of
    # issuing a second identical call. This replaces the previous
    # engine's level-scoped "runner/alias" bookkeeping and is strictly
    # more general - it dedupes across supersteps too, not just within
    # one.
    in_flight: dict[str, asyncio.Future] = field(default_factory=dict)
    cancelled: bool = False
    # The evidence-ledger attempt this run belongs to, so `_settle`
    # can turn each step's outcome into a claim with a verdict. None
    # when the context was rebuilt to resume a task in a fresh
    # process, where no attempt is open.
    attempt: Attempt | None = None


@dataclass(frozen=True)
class AttemptOutcome:
    """What one plan-and-execute pass produced.

    `failure_text` is what a retry is given: the plan that was tried
    and the errors it produced, formatted for a planner to read. Empty
    when nothing failed.
    """

    status: str
    failure_text: str
    correlation_id: str
    # True when the harness refused this attempt's plan as a repeat of
    # a refuted one. The blocker is already written; the loop stops.
    stalled: bool = False


def expected_output_keys(all_steps: list[PlanStep], step_index: int) -> set[str]:
    """What output key(s) a later step already expects `step_index` to
    return.

    Closes a real gap: the Planner (which invents the key name when it
    names a not-yet-existing skill) and the Capability Factory (which
    decides the synthesized skill's real `outputs`) are two independent
    LLM calls with no shared state. Feeding the already-committed key
    name into the synthesis prompt means the Factory knows exactly what
    shape is expected of it.
    """
    keys: set[str] = set()
    prefix = f"${step_index}."
    for other in all_steps:
        for value in other.args.values():
            if isinstance(value, str) and value.startswith(prefix):
                keys.add(value[len(prefix) :])
    return keys


def describe_step(step: PlanStep) -> str:
    return f"{step.skill_name}({step.args})"


def tool_result_cache_key(skill_name: str, args: dict[str, Any]) -> str:
    """Identical `skill_name` + `args` hash to the same key regardless
    of dict ordering - a read-only call is idempotent (spec §11)."""
    payload = json.dumps({"skill": skill_name, "args": args}, sort_keys=True, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def plan_to_json(steps: list[PlanStep]) -> list[dict[str, Any]]:
    return [
        {
            "skill_name": step.skill_name,
            "args": step.args,
            "depends_on": list(step.depends_on),
        }
        for step in steps
    ]


def plan_from_json(payload: list[dict[str, Any]]) -> list[PlanStep]:
    return [
        PlanStep(
            skill_name=raw["skill_name"],
            args=dict(raw.get("args") or {}),
            depends_on=list(raw.get("depends_on") or []),
        )
        for raw in payload or []
    ]


_FINISHED = ("completed", "failed")


def runnable_plan(*, status: str, mode: str, plan: list[dict[str, Any]] | None) -> list[dict]:
    """The stored plan of a finished task, if it may be run as-is in `execute` mode.

    A plan made in plan-only, dry-run or read-only mode was never executed; running it
    unchanged is how a person goes from "this is what Praxis would do" to doing it.
    Each mutating step still pauses for approval when it runs. Raises `ValueError`
    with the reason when the plan may not be run.
    """
    if status not in _FINISHED:
        raise ValueError(f"the task is not finished (status: {status})")
    if mode == ExecutionMode.EXECUTE.value:
        raise ValueError("the task already ran in execute mode; start a new task instead")
    if not plan:
        raise ValueError("the task has no plan to run")
    from praxis.agents.planner import CANNOT_FULFIL

    if any(step.get("skill_name") == CANNOT_FULFIL for step in plan):
        raise ValueError("the plan says the request cannot_fulfil; there is nothing to run")
    return list(plan)


def preset_plan(*, status: str, plan: list[dict[str, Any]] | None) -> list[PlanStep] | None:
    """Steps a task was created with, to run instead of planning, or None.

    Only on a task's first attempt, while its row is still `pending`: a retry after a
    failure re-plans from what went wrong, like any other task.
    """
    if status != "pending" or not plan:
        return None
    return plan_from_json(plan)
