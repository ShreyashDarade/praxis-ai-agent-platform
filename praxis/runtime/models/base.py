from __future__ import annotations

import abc
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

from praxis.runtime.kernel.types import Block, Message, Usage


@dataclass
class ModelRequest:
    system: str
    messages: list[Message]
    tools: list[dict[str, Any]] = field(default_factory=list)  # {name, description, input_schema}
    max_tokens: int = 4096


@dataclass
class TextDelta:
    text: str


@dataclass
class Completed:
    """The model's finished turn: content blocks in provider-neutral form."""

    blocks: list[Block]
    usage: Usage = field(default_factory=Usage)
    stop_reason: str = "end_turn"  # end_turn | tool_use | max_tokens


ModelEvent = TextDelta | Completed


class ModelClient(abc.ABC):
    name: str = "model"

    @abc.abstractmethod
    def stream(self, request: ModelRequest) -> AsyncIterator[ModelEvent]:
        """Yields zero or more `TextDelta`, then exactly one `Completed`."""

    async def complete(self, request: ModelRequest) -> Completed:
        """Convenience for callers that do not stream (compaction, summaries)."""
        final: Completed | None = None
        async for event in self.stream(request):
            if isinstance(event, Completed):
                final = event
        if final is None:
            raise RuntimeError("model stream ended without a Completed event")
        return final
