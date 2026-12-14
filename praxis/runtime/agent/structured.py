"""Structured outputs: ask for JSON matching a schema, then parse and check it."""

from __future__ import annotations

import json
import re
from typing import Any

from praxis.runtime.tools.base import validate_args

_FENCE = re.compile(r"```(?:json)?\s*(.+?)```", re.DOTALL)


def instruction(schema: dict[str, Any]) -> str:
    return (
        "\n\nWhen you are finished, reply with ONLY a JSON object (no prose, no code fence) "
        f"that matches this JSON schema:\n{json.dumps(schema)}"
    )


def parse(text: str, schema: dict[str, Any]) -> tuple[Any, str | None]:
    """(value, None) on success, (None, reason) otherwise."""
    candidates = [m.group(1) for m in _FENCE.finditer(text)] + [text]
    start, end = text.find("{"), text.rfind("}")
    if 0 <= start < end:
        candidates.append(text[start : end + 1])
    for raw in candidates:
        try:
            value = json.loads(raw.strip())
        except (ValueError, TypeError):
            continue
        if schema.get("type") == "object" and not isinstance(value, dict):
            return None, "the reply was JSON but not an object"
        problem = validate_args(schema, value) if isinstance(value, dict) else None
        return (None, problem) if problem else (value, None)
    return None, "the reply did not contain valid JSON"
