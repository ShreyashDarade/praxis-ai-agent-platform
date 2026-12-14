"""A deterministic model that replays a script; for demos and offline runs.

This is NOT a language model. It exists so every non-model part of the
runtime (tools, permissions, hooks, checkpoints, surfaces) can be exercised
for real without network access or spend.
"""

from __future__ import annotations

import itertools
from collections.abc import AsyncIterator, Callable
from typing import Any

from praxis.runtime.kernel.types import Block, Usage
from praxis.runtime.models.base import Completed, ModelClient, ModelEvent, ModelRequest, TextDelta

_IDS = itertools.count(1)
Step = list[Block] | Callable[[ModelRequest], list[Block]]


def text(value: str) -> Block:
    return {"type": "text", "text": value}


def call(name: str, call_id: str | None = None, **arguments: Any) -> Block:
    call_id = call_id or f"toolu_{name}_{next(_IDS)}"
    return {"type": "tool_use", "id": call_id, "name": name, "input": arguments}


class ScriptedModel(ModelClient):
    name = "scripted"

    def __init__(self, steps: list[Step]) -> None:
        self._steps = list(steps)
        self.requests: list[ModelRequest] = []

    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelEvent]:
        self.requests.append(request)
        step = self._steps.pop(0) if self._steps else [text("(script finished)")]
        blocks = step(request) if callable(step) else step
        for block in blocks:
            if block["type"] == "text":
                yield TextDelta(block["text"])
        used_tool = any(b["type"] == "tool_use" for b in blocks)
        yield Completed(
            blocks=blocks, usage=Usage(10, 5), stop_reason="tool_use" if used_tool else "end_turn"
        )


def from_config(config) -> ModelClient:
    """`provider = "scripted"`: `model.name` is "echo" or a path to a JSON script.

    A script is a list of steps; each step is the list of content blocks the model
    "says" on one call, e.g. `[[{"type":"tool_use","name":"bash","input":{"command":"ls"}}],
    [{"type":"text","text":"done"}]]`. It exists so real processes (the CLI, the HTTP
    and stdio servers) can be exercised deterministically, offline and free.
    """
    import json
    from pathlib import Path

    if config.name == "echo":

        def echo(request: ModelRequest) -> list[Block]:
            last = next(
                (m for m in reversed(request.messages) if m.role == "user" and m.text()), None
            )
            return [text(f"echo: {last.text() if last else ''}")]

        return ScriptedModel([echo] * 1000)
    steps = json.loads(Path(config.name).read_text(encoding="utf-8"))
    return ScriptedModel(steps)
