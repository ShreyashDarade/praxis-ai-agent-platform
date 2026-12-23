# praxis/api/routes/agents.py
"""The specialist catalogue and the delegation limits that bound it.

Praxis shipped five specialists, task contracts, per-agent budgets, a
delegation registry and a critic - and no way to see any of it from
outside the process. A capability nobody can enumerate is a capability
nobody can plan around, review, or safely rely on.

Built-in specialists are read-only here. A tenant can also define its own (POST
/agents): instructions plus a set of read-only skills and a budget, stored per tenant
and run by `praxis.agents.custom.CustomAgent`. Neither kind can be run directly from this
route: a specialist is *invoked* by planning a
`delegate_to_specialist` step through `POST /intent`, so that every
delegation goes through the same approval gate, risk tiering, audit
trail and re-plan loop as any other skill. An endpoint that ran a
specialist directly would be a second execution path around all of
those controls, which is precisely the kind of side door the rest of
this codebase is built to avoid.

What the catalogue is for: a caller (or a person writing an intent)
can see which specialists exist, what each is for, which tools each is
permitted, and what its default budget is - the same manifest the
supervisor routes on.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from praxis.agents import custom
from praxis.agents.delegation import DelegationLimits
from praxis.agents.subagent import all_manifests, discover_agents, get_agent
from praxis.api.dependencies import require
from praxis.security.policy import Permission
from praxis.security.principal import Principal

router = APIRouter(prefix="/agents", tags=["agents"])


class AgentBody(BaseModel):
    name: str | None = None
    description: str = ""
    instructions: str = ""
    tools: list[str] = Field(default_factory=list)
    required_permissions: list[str] = Field(default_factory=list)
    supported_connectors: list[str] = Field(default_factory=list)
    keywords: list[str] = Field(default_factory=list)
    model_purpose: str = "planning"
    default_budget: dict[str, Any] = Field(default_factory=dict)


@router.get("")
async def list_agents(
    principal: Annotated[Principal, Depends(require(Permission.SKILL_READ))],
) -> dict[str, Any]:
    """Every registered specialist, with the limits delegation enforces.

    `limits` travels with the list because they are what makes a plan
    that fans out widely fail predictably rather than at an arbitrary
    point: a caller can see the ceiling before planning against it.
    """
    discover_agents()
    limits = DelegationLimits()
    try:
        mine = [spec.to_dict() for spec in await custom.list_specs(principal.tenant_id)]
    except Exception:  # noqa: BLE001 - no database: only the built-in specialists exist
        mine = []
    return {
        "agents": [{**manifest.to_dict(), "custom": False} for manifest in all_manifests()] + mine,
        "limits": {
            "max_depth": limits.max_depth,
            "max_concurrency": limits.max_concurrency,
            "max_children_per_task": limits.max_children_per_task,
        },
        "invoked_via": ("POST /intent with a plan step naming the 'delegate_to_specialist' skill"),
    }


@router.get("/skills")
async def agent_skills(
    principal: Annotated[Principal, Depends(require(Permission.SKILL_READ))],
) -> dict[str, Any]:
    """The skills an agent can be built from; only read-only ones may be chosen."""
    del principal
    from praxis.capabilities.registry import all_skills
    from praxis.skills import discover_skills

    discover_skills()
    skills = [
        {
            "name": skill.name,
            "risk": skill.risk,
            "inputs": dict(skill.inputs),
            "description": (type(skill).__doc__ or "").strip().split("\n")[0],
            "allowed": skill.risk == "read_only" and skill.name != "delegate_to_specialist",
        }
        for skill in all_skills()
    ]
    return {"skills": sorted(skills, key=lambda s: (not s["allowed"], s["name"]))}


@router.get("/{name}")
async def get_agent_manifest(
    name: str,
    principal: Annotated[Principal, Depends(require(Permission.SKILL_READ))],
) -> dict[str, Any]:
    discover_agents()
    try:
        return {**get_agent(name).manifest.to_dict(), "custom": False}
    except KeyError:
        pass
    spec = await custom.get_spec(principal.tenant_id, name)
    if spec is None:
        raise HTTPException(status_code=404, detail=f"no agent named '{name}'")
    return spec.to_dict()


@router.post("", status_code=201)
async def create_agent(
    body: AgentBody,
    principal: Annotated[Principal, Depends(require(Permission.SKILL_SYNTHESIZE))],
) -> dict[str, Any]:
    """Defines a specialist for this tenant from read-only skills."""
    try:
        spec = custom.validate(body.model_dump())
        saved = await custom.save_spec(
            principal.tenant_id, spec, user_id=principal.user_id, create=True
        )
    except custom.CustomAgentError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return saved.to_dict()


@router.put("/{name}")
async def update_agent(
    name: str,
    body: AgentBody,
    principal: Annotated[Principal, Depends(require(Permission.SKILL_SYNTHESIZE))],
) -> dict[str, Any]:
    if body.name and body.name != name:
        raise HTTPException(status_code=422, detail="an agent cannot be renamed; create a new one")
    discover_agents()
    if name in {m.name for m in all_manifests()}:
        raise HTTPException(status_code=403, detail=f"'{name}' is built in and cannot be edited")
    try:
        spec = custom.validate({**body.model_dump(), "name": name}, existing_name=name)
        saved = await custom.save_spec(
            principal.tenant_id, spec, user_id=principal.user_id, create=False
        )
    except custom.CustomAgentError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"no agent named '{name}'") from exc
    return saved.to_dict()


@router.delete("/{name}")
async def delete_agent(
    name: str,
    principal: Annotated[Principal, Depends(require(Permission.SKILL_SYNTHESIZE))],
) -> dict[str, Any]:
    if not await custom.delete_spec(principal.tenant_id, name):
        raise HTTPException(status_code=404, detail=f"no custom agent named '{name}'")
    return {"deleted": name}

