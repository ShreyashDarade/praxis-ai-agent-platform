# praxis/agents/planner.py
"""The Planner (spec §7): decomposes an intent into a structured step
list the Orchestrator turns into an execution graph (§8).

Every LLM call goes through the `LLMCatalogue` by purpose (`"planning"`
- never a hardcoded model name) and every prompt through the
`PromptManager` by `name@version` (`plan_intent@v2`) - no inline prompt
string, per spec §7.

**v2 (Phase 11)**: v1's "never invent a skill name that isn't listed"
rule made real, LLM-driven capability synthesis (spec §3's "NO MATCH ->
synthesize", §16.2's dashboard walkthrough) structurally unreachable
from a real Planner call - the Orchestrator only ever triggers synthesis
when a `PlanStep` names an unregistered skill
(`Orchestrator._synthesize_missing_skill`), but v1 explicitly forbade
the model from ever doing that. Every synthesis-triggering test before
this phase used a hand-rolled `_FakePlanner` specifically to route
around this - it was a real, latent gap, invisible until Phase 11's
end-to-end test actually drove a real Planner call against an intent
with no fitting skill. v2 adds the explicit escape hatch: prefer an
existing skill whenever one genuinely fits, but invent a new
snake_case `skill_name` when none does, which is exactly the signal
`_synthesize_missing_skill` already needed.

The model is asked to answer with a bare JSON array (see
`praxis/llm/prompts/plan_intent/v2.jinja2`), but real models routinely
wrap JSON in a ```json ... ``` fence anyway - `_strip_code_fence`
tolerates that. `parse_plan_response` is a standalone, non-async
helper deliberately kept separate from any real LLM call so tests can
exercise the malformed-JSON-response error path directly, against a
hand-written bad string, without needing to provoke a real bad model
response.
"""

from __future__ import annotations

import json
import re
from typing import Any

from praxis.capabilities.skill import Skill
from praxis.core.execution_graph import PlanStep
from praxis.core.interfaces import Connector
from praxis.llm.catalogue import LLMCatalogue
from praxis.llm.prompt_manager import PromptManager

_PLAN_PROMPT_NAME = "plan_intent"
_PLAN_PROMPT_VERSION = "v4"

_CODE_FENCE_RE = re.compile(r"^```(?:json)?\s*\n?(.*?)\n?```\s*$", re.DOTALL)


def _strip_code_fence(text: str) -> str:
    """Strips a ```json ... ``` (or bare ``` ... ```) wrapper if present.

    Real models often wrap JSON output in a markdown code fence despite
    being asked not to - this tolerates that instead of failing parsing
    on it. Text with no fence passes through unchanged (just stripped).
    """
    stripped = text.strip()
    match = _CODE_FENCE_RE.match(stripped)
    return match.group(1).strip() if match else stripped


def parse_plan_response(response: str) -> list[PlanStep]:
    """Parses a Planner LLM response into `PlanStep`s.

    Raises `ValueError` with a clear, specific message (never an opaque
    `json.JSONDecodeError` or `KeyError`) when the response isn't valid
    JSON, isn't a JSON array, or an element is missing the required
    `skill_name` field.
    """
    candidate = _strip_code_fence(response)
    try:
        raw: Any = json.loads(candidate)
    except json.JSONDecodeError as exc:
        raise ValueError(
            f"Planner response was not valid JSON ({exc}); raw response: {response!r}"
        ) from exc

    if not isinstance(raw, list):
        raise ValueError(
            f"Planner response must be a JSON array of steps, got {type(raw).__name__}: {raw!r}"
        )

    steps: list[PlanStep] = []
    for position, item in enumerate(raw):
        if not isinstance(item, dict) or "skill_name" not in item:
            raise ValueError(
                f"Planner response step {position} is malformed - expected an object with a "
                f"'skill_name' key, got: {item!r}"
            )
        steps.append(
            PlanStep(
                skill_name=item["skill_name"],
                args=dict(item.get("args") or {}),
                depends_on=list(item.get("depends_on") or []),
            )
        )
    return steps


class Planner:
    """Decomposes an intent into a `list[PlanStep]` via a real `"planning"` LLM call."""

    def __init__(self, catalogue: LLMCatalogue, prompt_manager: PromptManager) -> None:
        self._catalogue = catalogue
        self._prompt_manager = prompt_manager

    async def plan(
        self,
        intent_text: str,
        available_skills: list[Skill],
        *,
        connector: Connector | None = None,
        prior_failures: str = "",
        prior_episodes: str = "",
        refuted_claims: str = "",
        synthesis_available: bool = True,
    ) -> list[PlanStep]:
        # inputs/outputs are formatted to a plain string here, in Python,
        # rather than with a nested {% for %} inside the template: Jinja's
        # `trim_blocks=True` (praxis.llm.prompt_manager.PromptManager's
        # Environment setting, shared by every prompt) eats the newline
        # immediately following *any* block tag, including one sitting
        # mid-line right before that line's own terminating newline - a
        # nested per-key loop ending a line triggers exactly that,
        # silently merging it with the next line. Formatting in Python
        # sidesteps the whole class of bug rather than fighting Jinja
        # whitespace control block-tag-by-block-tag.
        # Real connector schema (dialect included) resolved once, up
        # front, exactly like the Capability Factory's own synthesis
        # prompt already does (`capability_factory.synthesize`'s
        # `connector_schema_text`) - without this, the Planner has no
        # way to know a connector introduced to it in casual wording as
        # "Postgres" is actually backed by SQLite (or vice versa), and
        # writes dialect-specific SQL (e.g. `date_trunc`) purely from
        # the intent text's own phrasing, which then fails for real
        # against whatever the connector actually is.
        connector_schema_text: str | None = None
        if connector is not None:
            description = await connector.describe()
            connector_schema_text = json.dumps(description.schema, indent=2, default=str)

        prompt = self._prompt_manager.render(
            _PLAN_PROMPT_NAME,
            _PLAN_PROMPT_VERSION,
            intent_text=intent_text,
            connector_schema=connector_schema_text,
            # What a previous attempt tried and how it failed. Empty on
            # the first attempt; on a retry it is the difference between
            # guessing again and correcting a known mistake.
            prior_failures=prior_failures,
            # What this deployment already learned from answering
            # similar intents. Written on every task by
            # `Orchestrator._record_episode`; until now nothing read it
            # back, which made episodic memory write-only.
            prior_episodes=prior_episodes,
            # The evidence ledger's verdicts on every step tried so
            # far (`praxis.orchestration.harness.Ledger.refuted_summary`).
            # Structured where `prior_failures` is prose: which steps
            # are dead ends, which worked, which were never reached.
            refuted_claims=refuted_claims,
            # Whether an unknown skill name can become a synthesized skill.
            # When it cannot, the prompt forbids inventing names and asks
            # for an explicit `cannot_fulfil` step instead.
            synthesis_available=synthesis_available,
            skills=[
                {
                    "name": skill.name,
                    "risk": skill.risk,
                    "inputs": _format_params(skill.inputs),
                    "outputs": _format_params(skill.outputs),
                }
                for skill in available_skills
            ],
        )
        response = await self._catalogue.complete("planning", prompt)
        return parse_plan_response(response)


# The step a planner returns when no available skill can do the job and none
# can be synthesized (plan prompt v4).
CANNOT_FULFIL = "cannot_fulfil"


def _format_params(params: dict[str, str]) -> str:
    return ", ".join(f"{name} ({description})" for name, description in params.items())
