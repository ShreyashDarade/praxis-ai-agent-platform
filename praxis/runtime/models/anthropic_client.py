"""Anthropic Messages adapter (streaming, tool use)."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from typing import Any

from praxis.runtime.config.schema import ModelSection
from praxis.runtime.kernel.errors import ConfigError
from praxis.runtime.kernel.types import Usage
from praxis.runtime.models.base import Completed, ModelClient, ModelEvent, ModelRequest, TextDelta


class AnthropicModel(ModelClient):
    def __init__(self, config: ModelSection, env: dict[str, str] | None = None) -> None:
        import anthropic

        env = dict(os.environ if env is None else env)
        key_env = config.api_key_env or "ANTHROPIC_API_KEY"
        key = env.get(key_env)
        if not key:
            raise ConfigError(f"environment variable {key_env} is not set")
        if key.startswith("sk-") and not key.startswith("sk-ant-") and config.base_url is None:
            raise ConfigError(f"{key_env} does not look like an Anthropic key; refusing to send it")
        self._config = config
        self.name = config.name
        self._client = anthropic.AsyncAnthropic(
            api_key=key, base_url=config.base_url, timeout=config.request_timeout_seconds
        )

    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelEvent]:
        params: dict[str, Any] = {
            "model": self._config.name,
            "max_tokens": min(request.max_tokens, self._config.max_tokens),
            "system": request.system,
            "messages": [m.to_api() for m in request.messages],
        }
        if request.tools:
            params["tools"] = request.tools
        if self._config.temperature is not None:
            params["temperature"] = self._config.temperature

        async with self._client.messages.stream(**params) as stream:
            async for event in stream:
                if event.type == "content_block_delta" and event.delta.type == "text_delta":
                    yield TextDelta(event.delta.text)
            final = await stream.get_final_message()

        blocks: list[dict[str, Any]] = []
        for block in final.content:
            if block.type == "text":
                blocks.append({"type": "text", "text": block.text})
            elif block.type == "tool_use":
                blocks.append(
                    {
                        "type": "tool_use",
                        "id": block.id,
                        "name": block.name,
                        "input": dict(block.input),
                    }
                )
        stops = {
            "tool_use": "tool_use",
            "max_tokens": "max_tokens",
            "refusal": "end_turn",
            "pause_turn": "end_turn",
        }
        stop = stops.get(final.stop_reason, "end_turn")
        yield Completed(
            blocks=blocks,
            usage=Usage(final.usage.input_tokens, final.usage.output_tokens),
            stop_reason=stop,
        )
