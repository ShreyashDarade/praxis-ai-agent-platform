"""OpenAI Chat Completions adapter (streaming, tool calls)."""

from __future__ import annotations

import json
import os
from collections.abc import AsyncIterator
from typing import Any

from praxis.runtime.config.schema import ModelSection
from praxis.runtime.kernel.errors import ConfigError
from praxis.runtime.kernel.types import Block, Message, Usage
from praxis.runtime.models.base import Completed, ModelClient, ModelEvent, ModelRequest, TextDelta


def to_openai_messages(system: str, messages: list[Message]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = [{"role": "system", "content": system}] if system else []
    for message in messages:
        if message.role == "assistant":
            calls = [
                {
                    "id": b["id"],
                    "type": "function",
                    "function": {"name": b["name"], "arguments": json.dumps(b.get("input", {}))},
                }
                for b in message.content
                if b.get("type") == "tool_use"
            ]
            entry: dict[str, Any] = {"role": "assistant", "content": message.text() or None}
            if calls:
                entry["tool_calls"] = calls
            out.append(entry)
            continue
        text_parts: list[str] = []
        image_parts: list[dict[str, Any]] = []
        for block in message.content:
            if block.get("type") == "tool_result":
                content = block.get("content", "")
                if isinstance(content, list):
                    text = "".join(c.get("text", "") for c in content if c.get("type") == "text")
                    for c in content:
                        if c.get("type") == "image":
                            src = c.get("source", {})
                            url = f"data:{src.get('media_type')};base64,{src.get('data')}"
                            image_parts.append({"type": "image_url", "image_url": {"url": url}})
                    content = text
                out.append(
                    {"role": "tool", "tool_call_id": block["tool_use_id"], "content": str(content)}
                )
            elif block.get("type") == "text":
                text_parts.append(block.get("text", ""))
        if image_parts:
            # Tool messages are text-only in the Chat Completions API; images follow as a user turn.
            out.append(
                {
                    "role": "user",
                    "content": [{"type": "text", "text": "Images from the tool results above:"}]
                    + image_parts,
                }
            )
        if text_parts:
            out.append({"role": "user", "content": "".join(text_parts)})
    return out


def to_openai_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "type": "function",
            "function": {
                "name": t["name"],
                "description": t["description"],
                "parameters": t["input_schema"],
            },
        }
        for t in tools
    ]


# Models that refused reasoning together with function tools: they get "none" with tools.
_NO_EFFORT_WITH_TOOLS: set[str] = set()


class OpenAIModel(ModelClient):
    def __init__(self, config: ModelSection, env: dict[str, str] | None = None) -> None:
        import openai

        env = dict(os.environ if env is None else env)
        key_env = config.api_key_env or "OPENAI_API_KEY"
        key = env.get(key_env)
        if not key:
            raise ConfigError(f"environment variable {key_env} is not set")
        if key.startswith("sk-ant-") and config.base_url is None:
            # Never send another vendor's credential to OpenAI.
            raise ConfigError(f"{key_env} holds an Anthropic key; refusing to send it to OpenAI")
        self._config = config
        self.name = config.name
        self._client = openai.AsyncOpenAI(
            api_key=key, base_url=config.base_url, timeout=config.request_timeout_seconds
        )

    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelEvent]:
        params: dict[str, Any] = {
            "model": self._config.name,
            "messages": to_openai_messages(request.system, request.messages),
            "max_completion_tokens": min(request.max_tokens, self._config.max_tokens),
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        if request.tools:
            params["tools"] = to_openai_tools(request.tools)
        effort = self._config.reasoning_effort or {
            "low": "low",
            "medium": "medium",
            "high": "high",
            "xhigh": "high",
            "max": "high",
        }.get(self._config.effort or "")
        if request.tools and self._config.name in _NO_EFFORT_WITH_TOOLS:
            params["reasoning_effort"] = "none"
        elif effort:
            params["reasoning_effort"] = effort
        if self._config.temperature is not None:
            params["temperature"] = self._config.temperature

        text: list[str] = []
        calls: dict[int, dict[str, str]] = {}
        usage, finish = Usage(), "stop"
        try:
            response = await self._client.chat.completions.create(**params)
        except Exception as exc:  # noqa: BLE001 - only the one refusal below is retried
            # Some models (gpt-6-luna) reason by default and refuse reasoning together
            # with function tools on Chat Completions. Nothing has streamed yet, so ask
            # again with reasoning_effort "none", and do so for this model from now on.
            message = str(exc)
            if not request.tools or params.get("reasoning_effort") == "none" or (
                "reasoning_effort" not in message
            ):
                raise
            _NO_EFFORT_WITH_TOOLS.add(self._config.name)
            params["reasoning_effort"] = "none"
            response = await self._client.chat.completions.create(**params)
        async for chunk in response:
            if chunk.usage:
                usage = Usage(chunk.usage.prompt_tokens or 0, chunk.usage.completion_tokens or 0)
            for choice in chunk.choices:
                delta = choice.delta
                refusal = getattr(delta, "refusal", None)
                if refusal:
                    text.append(refusal)
                    yield TextDelta(refusal)
                if delta.content:
                    text.append(delta.content)
                    yield TextDelta(delta.content)
                for call in delta.tool_calls or []:
                    slot = calls.setdefault(call.index, {"id": "", "name": "", "args": ""})
                    slot["id"] = call.id or slot["id"]
                    if call.function:
                        slot["name"] = call.function.name or slot["name"]
                        slot["args"] += call.function.arguments or ""
                finish = choice.finish_reason or finish

        blocks: list[Block] = []
        if text:
            blocks.append({"type": "text", "text": "".join(text)})
        for index in sorted(calls):
            slot = calls[index]
            try:
                arguments = json.loads(slot["args"] or "{}")
            except json.JSONDecodeError:
                arguments = {"_raw_arguments": slot["args"]}
            blocks.append(
                {"type": "tool_use", "id": slot["id"], "name": slot["name"], "input": arguments}
            )
        if calls and finish == "length":
            stop = "max_tokens"  # tool arguments were cut off; they will fail JSON parsing
        else:
            stop = "tool_use" if calls else ("max_tokens" if finish == "length" else "end_turn")
        yield Completed(blocks=blocks, usage=usage, stop_reason=stop)
