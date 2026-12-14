"""Context compaction: shrink old history, keep recent turns verbatim.

Strategies are registered by name (`context.strategy` in settings) so a
deployment can add its own. Two ship built in:

  llm_summary          the model writes a summary that replaces old turns
  prune_tool_results   old tool outputs become short stubs; nothing is lost
                       except bulk, and no model call is made

Invariant: a cut never separates a `tool_use` from its `tool_result`; the
kept tail always starts at a real user prompt.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from praxis.runtime.config.schema import ContextSection
from praxis.runtime.kernel.registry import Registry
from praxis.runtime.kernel.types import Message, estimate_tokens, message_tokens
from praxis.runtime.models.base import ModelClient, ModelRequest

SUMMARY_PROMPT = (
    "Summarize the conversation so far so work can continue without the original messages. "
    "Use these headings, and keep only facts: Objectives (still active); Decisions (and why); "
    "Files (paths created, changed or important to read); Work completed (commands run and "
    "their outcomes, errors and how they were fixed); Pending (what is left, in order). "
    "Drop greetings, repeated content and anything already superseded. Be concise."
)


@dataclass
class CompactionResult:
    messages: list[Message]
    before_tokens: int
    after_tokens: int
    strategy: str
    compacted: bool


Strategy = Callable[
    [list[Message], ContextSection, ModelClient | None, str], Awaitable[list[Message]]
]
STRATEGIES: Registry[Strategy] = Registry("compaction strategy")


def total_tokens(messages: list[Message]) -> int:
    return sum(message_tokens(m) for m in messages)


def _is_real_user_prompt(message: Message) -> bool:
    return message.role == "user" and any(b.get("type") == "text" for b in message.content)


def split_point(messages: list[Message], keep_recent: int) -> int | None:
    """Index where the kept tail begins, or None if nothing can be cut safely."""
    for index in range(len(messages) - keep_recent, 0, -1):
        if _is_real_user_prompt(messages[index]):
            return index
    return None


def _transcript(messages: list[Message], limit_chars: int = 60_000) -> str:
    lines: list[str] = []
    for m in messages:
        for block in m.content:
            kind = block.get("type")
            if kind == "text":
                lines.append(f"{m.role}: {block['text']}")
            elif kind == "tool_use":
                lines.append(f"assistant called {block['name']}({block.get('input')})")
            elif kind == "tool_result":
                lines.append(f"tool result: {str(block.get('content', ''))[:600]}")
    text = "\n".join(lines)
    return text[-limit_chars:]


@STRATEGIES.add("llm_summary")
async def llm_summary(messages, config, model, instructions):
    cut = split_point(messages, config.keep_recent_messages)
    if cut is None or model is None:
        return messages
    prompt = SUMMARY_PROMPT + (f"\nExtra focus: {instructions}" if instructions else "")
    reply = await model.complete(
        ModelRequest(
            system=prompt,
            messages=[Message.user(_transcript(messages[:cut]))],
            max_tokens=config.summary_max_tokens,
        )
    )
    summary = "".join(b.get("text", "") for b in reply.blocks if b["type"] == "text").strip()
    if not summary:
        return messages
    head = Message.user(f"<conversation_summary>\n{summary}\n</conversation_summary>")
    ack = Message.assistant(
        [{"type": "text", "text": "Understood. I have the summary of our earlier work."}]
    )
    return [head, ack, *messages[cut:]]


@STRATEGIES.add("prune_tool_results")
async def prune_tool_results(messages, config, model, instructions):
    cut = split_point(messages, config.keep_recent_messages)
    if cut is None:
        return messages
    limit = config.tool_result_stub_chars
    pruned: list[Message] = []
    for index, message in enumerate(messages):
        if index >= cut:
            pruned.append(message)
            continue
        blocks = []
        for block in message.content:
            if block.get("type") == "tool_result" and len(str(block.get("content", ""))) > limit:
                original = str(block["content"])
                block = {
                    **block,
                    "content": f"{original[:limit]}... [pruned {len(original) - limit} chars]",
                }
            blocks.append(block)
        pruned.append(Message(message.role, blocks))
    return pruned


class Compactor:
    def __init__(self, config: ContextSection, model: ModelClient | None) -> None:
        self._config = config
        self._model = model

    def should_compact(self, messages: list[Message], last_input_tokens: int = 0) -> bool:
        used = max(last_input_tokens, total_tokens(messages))
        return used >= self._config.window_tokens * self._config.compact_at_fraction

    async def compact(self, messages: list[Message], instructions: str = "") -> CompactionResult:
        before = total_tokens(messages)
        strategy = STRATEGIES.get(self._config.strategy)
        new = await strategy(messages, self._config, self._model, instructions)
        after = total_tokens(new)
        return CompactionResult(
            new, before, after, self._config.strategy, compacted=new is not messages
        )


__all__ = ["STRATEGIES", "CompactionResult", "Compactor", "estimate_tokens", "split_point"]
