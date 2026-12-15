"""The auto-mode classifier: a model judges one action against allow / soft-deny / hard-deny rules.

Verdicts: allow (run it), ask (a person decides: soft deny), deny (refuse: hard deny).
A classifier failure or an unparseable answer is "ask", never "allow".
"""

from __future__ import annotations

import json
from typing import Any

from praxis.runtime.config.schema import AUTO_MODE_DEFAULTS, AutoModeSection

SYSTEM = (
    "You are the permission classifier of a coding agent running in auto mode. Judge ONE "
    "action. Hard-deny rules always win; then soft-deny (a person must decide); then allow. "
    "When unsure, choose ask. Answer with ONLY JSON: "
    '{"verdict": "allow" | "ask" | "deny", "rule": "<the rule that decided>", '
    '"reason": "<one sentence>"}'
)


def effective_rules(cfg: AutoModeSection) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for key in ("allow", "soft_deny", "hard_deny"):
        rules: list[str] = []
        for item in getattr(cfg, key):
            rules.extend(AUTO_MODE_DEFAULTS[key] if item == "$defaults" else [item])
        out[key] = rules
    return out


def build_prompt(
    cfg: AutoModeSection, tool: str, args: dict[str, Any], cwd: str, reason: str
) -> str:
    rules = effective_rules(cfg)

    def block(title: str, items: list[str]) -> str:
        return f"{title}:\n" + ("\n".join(f"- {r}" for r in items) or "- (none)")

    env = f"\nProject environment: {cfg.environment}" if cfg.environment else ""
    return (
        f"Workspace: {cwd}{env}\n\n"
        f"{block('Hard deny', rules['hard_deny'])}\n\n{block('Soft deny', rules['soft_deny'])}"
        f"\n\n{block('Allow', rules['allow'])}\n\n"
        f"Action: tool `{tool}` with arguments:\n{json.dumps(args, default=str)[:6000]}\n"
        f"(The static rules said: {reason})"
    )


def parse_verdict(text: str) -> tuple[str, str]:
    from praxis.runtime.hooks.runner import parse_decision

    data = parse_decision(text) or {}
    verdict = str(data.get("verdict", "ask")).lower()
    if verdict not in ("allow", "ask", "deny"):
        verdict = "ask"
    why = str(data.get("reason") or "")
    rule = str(data.get("rule") or "")
    return verdict, (f"{why} [{rule}]" if rule else why) or "no reason given"
