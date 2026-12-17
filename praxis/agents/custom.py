# ruff: noqa: E501
# praxis/agents/custom.py
"""Custom specialists: agents a tenant defines from the console, built from skills.

A built-in specialist is a Python class. A custom one is a row (`custom_agents`):
instructions, the registered skills it may call, routing keywords and a budget. It runs
as `CustomAgent`, a generic specialist that works step by step: each step the model
either calls one of the agent's skills or finishes with its result.

It is reached exactly like a built-in one, through the `delegate_to_specialist` skill, so
the same delegation limits, budget, critic and audit trail apply. Two rules keep that
honest:

- **Read-only skills only.** Delegation is itself a read-only skill; a custom agent that
  could mutate would be a way past the approval gate. A mutating skill is refused when
  the agent is saved, and checked again when it runs.
- **Tenant-scoped.** An agent is visible to, and runnable by, its own tenant only, and
  may not take the name of a built-in specialist.
"""

from __future__ import annotations

import copy
import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import structlog

from praxis.agents.contract import SpecialistResult
from praxis.agents.subagent import (
    AgentContext,
    AgentManifest,
    SubAgent,
    all_manifests,
    discover_agents,
)
from praxis.llm.budget import Budget

_logger = structlog.get_logger(__name__)

NAME_RE = re.compile(r"^[a-z][a-z0-9_]{2,47}$")
DEFAULT_STEPS = 6
MAX_STEPS = 20
MAX_OBSERVATION = 6000
BUDGET_KEYS = ("max_tokens", "max_cost_usd", "max_llm_calls", "max_wall_clock_seconds")


class CustomAgentError(ValueError):
    """A definition that cannot be saved, with a reason a person can act on."""


@dataclass
class CustomAgentSpec:
    name: str
    description: str
    instructions: str
    tools: list[str]
    required_permissions: list[str]
    supported_connectors: list[str]
    keywords: list[str]
    model_purpose: str
    default_budget: dict[str, Any]
    version: int = 1
    created_by: str | None = None
    updated_at: str | None = None

    def manifest(self, owner: str = "") -> AgentManifest:
        budget = {
            k: v for k, v in self.default_budget.items() if k in BUDGET_KEYS and v is not None
        }
        return AgentManifest(
            name=self.name,
            description=self.description,
            version=f"{self.version}.0.0",
            owner=owner,
            tools=tuple(self.tools),
            required_permissions=tuple(self.required_permissions),
            supported_connectors=tuple(self.supported_connectors),
            model_purpose=self.model_purpose,
            default_budget=Budget(**budget) if budget else Budget(max_llm_calls=DEFAULT_STEPS),
            keywords=tuple(self.keywords),
        )

    def to_dict(self) -> dict[str, Any]:
        out = self.manifest(owner=self.created_by or "").to_dict()
        out.update(
            custom=True,
            instructions=self.instructions,
            updated_at=self.updated_at,
            version=f"{self.version}.0.0",
        )
        return out


def _strings(value: Any, field: str, limit: int = 30) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise CustomAgentError(f"{field} must be a list of strings")
    cleaned = [v.strip() for v in value if v.strip()]
    if len(cleaned) > limit:
        raise CustomAgentError(f"{field} may list at most {limit} entries")
    return list(dict.fromkeys(cleaned))


def validate(payload: dict[str, Any], *, existing_name: str | None = None) -> CustomAgentSpec:
    """Checks a definition against the live registries; raises CustomAgentError."""
    from praxis.capabilities.registry import get_skill
    from praxis.llm.catalogue import LLMCatalogue
    from praxis.skills import discover_skills

    discover_agents()
    discover_skills()
    name = str(payload.get("name") or existing_name or "").strip()
    if not NAME_RE.match(name):
        raise CustomAgentError(
            "name must be 3-48 characters: lowercase letters, digits and underscores, "
            "starting with a letter (for example support_triager)"
        )
    if existing_name is None and name in {m.name for m in all_manifests()}:
        raise CustomAgentError(f"'{name}' is a built-in specialist; choose another name")
    description = str(payload.get("description") or "").strip()
    if not 10 <= len(description) <= 500:
        raise CustomAgentError("description must say what the agent is for in 10-500 characters")
    instructions = str(payload.get("instructions") or "").strip()
    if len(instructions) > 8000:
        raise CustomAgentError("instructions may be at most 8000 characters")

    tools = _strings(payload.get("tools"), "tools", limit=12)
    for tool in tools:
        if tool == "delegate_to_specialist":
            raise CustomAgentError("a custom agent cannot delegate to other agents")
        try:
            skill = get_skill(tool)
        except KeyError:
            raise CustomAgentError(f"no skill named '{tool}' is registered") from None
        if skill.risk != "read_only":
            raise CustomAgentError(
                f"'{tool}' changes things (risk: {skill.risk}); agents may use read-only skills "
                "only, so mutating actions stay separate steps that pass approval"
            )

    purpose = str(payload.get("model_purpose") or "planning")
    try:
        LLMCatalogue().model_for(purpose)
    except ValueError as exc:
        raise CustomAgentError(str(exc)) from None

    raw_budget = payload.get("default_budget") or {}
    if not isinstance(raw_budget, dict):
        raise CustomAgentError("default_budget must be an object")
    budget: dict[str, Any] = {}
    for key in BUDGET_KEYS:
        value = raw_budget.get(key)
        if value in (None, ""):
            continue
        if not isinstance(value, int | float) or isinstance(value, bool) or value <= 0:
            raise CustomAgentError(f"{key} must be a positive number")
        budget[key] = int(value) if key in ("max_tokens", "max_llm_calls") else float(value)
    if budget.get("max_llm_calls", DEFAULT_STEPS) > MAX_STEPS:
        raise CustomAgentError(f"max_llm_calls may be at most {MAX_STEPS}")

    return CustomAgentSpec(
        name=name,
        description=description,
        instructions=instructions,
        tools=tools,
        required_permissions=_strings(payload.get("required_permissions"), "required_permissions"),
        supported_connectors=_strings(payload.get("supported_connectors"), "supported_connectors"),
        keywords=_strings(payload.get("keywords"), "keywords"),
        model_purpose=purpose,
        default_budget=budget,
    )


# --------------------------------------------------------------------- storage


def _store():
    from praxis.config import Settings
    from praxis.persistence.db import PostgresStore

    return PostgresStore(Settings())


def _spec(row) -> CustomAgentSpec:
    return CustomAgentSpec(
        name=row.name,
        description=row.description,
        instructions=row.instructions,
        tools=list(row.tools or []),
        required_permissions=list(row.required_permissions or []),
        supported_connectors=list(row.supported_connectors or []),
        keywords=list(row.keywords or []),
        model_purpose=row.model_purpose,
        default_budget=dict(row.default_budget or {}),
        version=row.version,
        created_by=row.created_by,
        updated_at=row.updated_at.isoformat() if row.updated_at else None,
    )


async def list_specs(tenant_id: str) -> list[CustomAgentSpec]:
    from sqlalchemy import select

    from praxis.persistence.models import CustomAgentRecord

    async with _store().session() as s:
        rows = (
            await s.execute(
                select(CustomAgentRecord)
                .where(CustomAgentRecord.tenant_id == tenant_id)
                .order_by(CustomAgentRecord.name)
            )
        ).scalars()
        return [_spec(r) for r in rows]


async def get_spec(tenant_id: str, name: str) -> CustomAgentSpec | None:
    from sqlalchemy import select

    from praxis.persistence.models import CustomAgentRecord

    async with _store().session() as s:
        row = (
            await s.execute(
                select(CustomAgentRecord).where(
                    CustomAgentRecord.tenant_id == tenant_id, CustomAgentRecord.name == name
                )
            )
        ).scalar_one_or_none()
        return _spec(row) if row else None


async def save_spec(
    tenant_id: str, spec: CustomAgentSpec, *, user_id: str | None, create: bool
) -> CustomAgentSpec:
    from sqlalchemy import select

    from praxis.persistence.models import CustomAgentRecord

    async with _store().session() as s:
        row = (
            await s.execute(
                select(CustomAgentRecord).where(
                    CustomAgentRecord.tenant_id == tenant_id, CustomAgentRecord.name == spec.name
                )
            )
        ).scalar_one_or_none()
        if create and row is not None:
            raise CustomAgentError(f"an agent named '{spec.name}' already exists")
        if not create and row is None:
            raise KeyError(spec.name)
        if row is None:
            row = CustomAgentRecord(
                tenant_id=tenant_id, name=spec.name, created_by=user_id, version=1
            )
            s.add(row)
        else:
            row.version = (row.version or 1) + 1
        for field in ("description", "instructions", "tools", "required_permissions",
                      "supported_connectors", "keywords", "model_purpose", "default_budget"):  # fmt: skip
            setattr(row, field, getattr(spec, field))
        row.updated_at = datetime.now(UTC)
        await s.commit()
        await s.refresh(row)
        return _spec(row)


async def delete_spec(tenant_id: str, name: str) -> bool:
    from sqlalchemy import delete

    from praxis.persistence.models import CustomAgentRecord

    async with _store().session() as s:
        result = await s.execute(
            delete(CustomAgentRecord).where(
                CustomAgentRecord.tenant_id == tenant_id, CustomAgentRecord.name == name
            )
        )
        await s.commit()
        return bool(result.rowcount)


# --------------------------------------------------------------------- running

STEP_PROMPT = """You are {name}, a specialist agent. {description}

Your instructions from the people who set you up:
{instructions}

Your objective: {objective}

Inputs you were given (JSON):
{inputs}

Skills you may call (and nothing else):
{skills}

What has happened so far:
{history}

Answer with ONE JSON object and nothing else:
- to call a skill: {{"action": "call", "skill": "<name>", "args": {{...}}, "why": "<one sentence>"}}
- to finish: {{"action": "finish", "results": {{...}}, "summary": "<what you found>", "limitations": ["<caveat>", ...]}}
Finish as soon as you can answer. If a skill fails, try another approach or finish and say what is missing.
You have {remaining} step(s) left."""


def _parse_action(text: str) -> dict[str, Any]:
    stripped = text.strip()
    fence = re.match(r"^```(?:json)?\s*(.*?)\s*```$", stripped, re.S)
    if fence:
        stripped = fence.group(1)
    start, end = stripped.find("{"), stripped.rfind("}")
    if start < 0 or end < start:
        raise ValueError(f"not a JSON object: {text[:200]!r}")
    action = json.loads(stripped[start : end + 1])
    if not isinstance(action, dict) or action.get("action") not in ("call", "finish"):
        raise ValueError(f"expected action 'call' or 'finish': {text[:200]!r}")
    return action


def _short(value: Any) -> str:
    text = value if isinstance(value, str) else json.dumps(value, default=str)
    return text if len(text) <= MAX_OBSERVATION else text[:MAX_OBSERVATION] + " ...[cut]"


class CustomAgent(SubAgent):
    """Runs a CustomAgentSpec: the model picks a skill per step until it can answer."""

    def __init__(self, spec: CustomAgentSpec, tenant_id: str = "") -> None:
        self.spec = spec
        self.tenant_id = tenant_id
        self.manifest = spec.manifest(owner=spec.created_by or "")

    async def execute(self, context: AgentContext) -> SpecialistResult:
        from praxis.llm.catalogue import LLMCatalogue

        catalogue = LLMCatalogue(budget=context.budget)
        task_id = context.contract.task_id
        budget = context.contract.budget
        steps = min(
            MAX_STEPS, (budget.max_llm_calls if budget and budget.max_llm_calls else DEFAULT_STEPS)
        )
        skills_text = (
            "\n".join(
                f"- {name}: inputs {', '.join(f'{k} ({v})' for k, v in context.tools[name].inputs.items())}"
                for name in self.spec.tools
                if name in context.tools
            )
            or "(none: answer from the inputs alone)"
        )
        inputs = {k: v for k, v in context.contract.inputs.items() if _jsonable(v)}
        history: list[str] = []
        evidence: list[dict[str, Any]] = []
        errors: list[str] = []

        for step in range(steps):
            prompt = STEP_PROMPT.format(
                name=self.spec.name,
                description=self.spec.description,
                instructions=self.spec.instructions or "(none)",
                objective=context.contract.objective,
                inputs=json.dumps(inputs, default=str, indent=2)[:8000],
                skills=skills_text,
                history="\n".join(history) or "(nothing yet)",
                remaining=steps - step,
            )
            try:
                reply = await catalogue.complete(self.spec.model_purpose, prompt, max_tokens=4000)
                action = _parse_action(reply)
            except ValueError as exc:
                history.append(
                    f"step {step + 1}: your reply could not be read ({exc}); answer with JSON only"
                )
                errors.append(f"unreadable reply at step {step + 1}")
                continue

            if action["action"] == "finish":
                results = action.get("results") if isinstance(action.get("results"), dict) else {}
                if action.get("summary"):
                    results = {**results, "summary": str(action["summary"])}
                limitations = [str(x) for x in action.get("limitations") or [] if str(x).strip()]
                return SpecialistResult(
                    task_id=task_id,
                    succeeded=True,
                    results=results,
                    evidence=evidence,
                    limitations=limitations,
                    errors=[],
                    spend=context.budget.snapshot(),
                )

            name = str(action.get("skill") or "")
            args = action.get("args") if isinstance(action.get("args"), dict) else {}
            try:
                skill = context.tool(name)  # enforces the contract's authorized tools
                if getattr(skill, "risk", "read_only") != "read_only":
                    raise PermissionError(f"'{name}' is not read-only")
                output = await skill.run(
                    **args, tenant_id=self.tenant_id or context.tenant_id, task_id=task_id
                )
                evidence.append({"kind": "skill_call", "skill": name, "args": args, "ok": True})
                history.append(
                    f"step {step + 1}: called {name}({_short(args)}) -> {_short(output)}"
                )
            except Exception as exc:  # noqa: BLE001 - reported to the model and in errors
                evidence.append(
                    {
                        "kind": "skill_call",
                        "skill": name,
                        "args": args,
                        "ok": False,
                        "error": str(exc),
                    }
                )
                history.append(f"step {step + 1}: {name} failed: {exc}")
                errors.append(f"{name}: {exc}")

        return SpecialistResult(
            task_id=task_id,
            succeeded=False,
            evidence=evidence,
            errors=[*errors[-5:], f"{self.spec.name} did not finish within {steps} steps"],
            spend=context.budget.snapshot(),
        )


def _jsonable(value: Any) -> bool:
    try:
        json.dumps(value)
        return True
    except (TypeError, ValueError):
        return False


async def load_agent(tenant_id: str, name: str) -> CustomAgent | None:
    """The tenant's custom agent by name, or None (no database, or no such agent)."""
    try:
        spec = await get_spec(tenant_id, name)
    except Exception as exc:  # noqa: BLE001 - no database: there are no custom agents
        _logger.debug("custom_agents_unavailable", error=str(exc))
        return None
    return CustomAgent(spec, tenant_id) if spec else None


async def with_custom_agents(skills: list, tenant_id: str) -> list:
    """Shows the planner this tenant's custom agents, as choices for delegate_to_specialist."""
    if not tenant_id or not any(s.name == "delegate_to_specialist" for s in skills):
        return skills
    try:
        specs = await list_specs(tenant_id)
    except Exception:  # noqa: BLE001 - no database: nothing to add
        return skills
    if not specs:
        return skills
    extra = "; ".join(
        f"'{s.name}' ({s.description}{'; uses ' + ', '.join(s.tools) if s.tools else ''})"
        for s in specs
    )
    out = []
    for skill in skills:
        if skill.name == "delegate_to_specialist":
            skill = copy.copy(skill)
            skill.inputs = {
                **skill.inputs,
                "agent": f"{skill.inputs['agent']}. Custom agents in this workspace: {extra}",
            }
        out.append(skill)
    return out

