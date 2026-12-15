"""Provider-neutral conversation and event types.

Messages use Anthropic-style content blocks (`text`, `tool_use`,
`tool_result`) because they are the most general shape; other providers'
adapters translate at their boundary.
"""

from __future__ import annotations

import functools
import json
from dataclasses import asdict, dataclass, field
from typing import Any, Literal

Block = dict[str, Any]
Role = Literal["user", "assistant"]


@dataclass
class Message:
    role: Role
    content: list[Block]

    @classmethod
    def user(cls, text: str) -> Message:
        return cls("user", [{"type": "text", "text": text}])

    @classmethod
    def assistant(cls, blocks: list[Block]) -> Message:
        return cls("assistant", blocks)

    def text(self) -> str:
        return "".join(b.get("text", "") for b in self.content if b.get("type") == "text")

    def tool_uses(self) -> list[Block]:
        return [b for b in self.content if b.get("type") == "tool_use"]

    def to_api(self) -> dict[str, Any]:
        return {"role": self.role, "content": self.content}


@dataclass
class ToolOutput:
    text: str
    is_error: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0

    def add(self, other: Usage) -> None:
        self.input_tokens += other.input_tokens
        self.output_tokens += other.output_tokens


# Version of the event/HTTP/stdio contract. Bump the minor number for additive changes
# (new event kinds or fields) and the major number for anything a client must adapt to.
PROTOCOL_VERSION = "1.1"


@dataclass
class Event:
    """One thing that happened during a turn; JSON-serializable on purpose.

    This is the single stream every surface (terminal, HTTP, stdio, SDK)
    consumes, so a new surface needs no knowledge of the agent's internals.
    """

    kind: str
    data: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {"v": PROTOCOL_VERSION, **asdict(self)}

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), default=str)


@functools.lru_cache(maxsize=1)
def _encoding():
    """tiktoken's o200k_base (the GPT-4o/5/6 tokenizer), or None if unavailable.

    tiktoken fetches the BPE table once and caches it; offline with an empty
    cache it cannot load, and the estimate falls back to 4 chars per token.
    """
    try:
        import tiktoken

        return tiktoken.get_encoding("o200k_base")
    except Exception:  # noqa: BLE001 - any failure means "no tokenizer", not a crash
        return None


def estimate_tokens(text: str) -> int:
    """Token count for budgeting and compaction decisions.

    Exact for OpenAI's current models; for other providers a close estimate
    (closer than a character ratio, which over- or under-counts code and
    non-English text by 2x). Provider-reported usage, when present, still
    takes precedence in the compaction check.
    """
    encoding = _encoding()
    if encoding is None:
        return max(1, len(text) // 4)
    return max(1, len(encoding.encode(text, disallowed_special=())))


IMAGE_TOKENS = 1600  # a typical estimate for one image at up to ~1568px on its long side


def _strip_images(value: Any) -> tuple[Any, int]:
    """The content with base64 image data removed, and how many images there were."""
    if isinstance(value, list):
        out, count = [], 0
        for item in value:
            stripped, n = _strip_images(item)
            out.append(stripped)
            count += n
        return out, count
    if isinstance(value, dict):
        if value.get("type") == "image":
            return {"type": "image"}, 1
        out, count = {}, 0
        for k, v in value.items():
            stripped, n = _strip_images(v)
            out[k] = stripped
            count += n
        return out, count
    return value, 0


def message_tokens(message: Message) -> int:
    content, images = _strip_images(message.content)
    return estimate_tokens(json.dumps(content, default=str)) + images * IMAGE_TOKENS
