"""Anthropic Messages adapter (streaming, tool use)."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from typing import Any

from praxis.runtime.config.schema import ModelSection
from praxis.runtime.kernel.errors import ConfigError
from praxis.runtime.kernel.types import Usage
from praxis.runtime.models.base import Completed, ModelClient, ModelEvent, ModelRequest, TextDelta

THINKING_BUDGET = {"low": 2048, "medium": 8192, "high": 16384, "xhigh": 32000, "max": 64000}


def cloud_client(config: ModelSection, env: dict[str, str], **extra: Any):
    """Claude on AWS Bedrock or Google Vertex AI: same Messages API, cloud credentials."""
    import anthropic

    if config.provider == "bedrock":
        region = config.region or env.get("AWS_REGION") or env.get("AWS_DEFAULT_REGION")
        if not region:
            raise ConfigError("Bedrock needs a region: set model.region or AWS_REGION")
        return anthropic.AsyncAnthropicBedrock(
            aws_region=region,
            timeout=config.request_timeout_seconds,
            base_url=config.base_url,
            **extra,
        )
    region = config.region or env.get("CLOUD_ML_REGION")
    project = config.project_id or env.get("ANTHROPIC_VERTEX_PROJECT_ID")
    if not region or not project:
        raise ConfigError(
            "Vertex AI needs a region and a project: set model.region and model.project_id "
            "(or CLOUD_ML_REGION and ANTHROPIC_VERTEX_PROJECT_ID)"
        )
    return anthropic.AsyncAnthropicVertex(
        region=region, project_id=project, timeout=config.request_timeout_seconds,
        base_url=config.base_url, **extra,
    )  # fmt: skip


class AnthropicModel(ModelClient):
    def __init__(self, config: ModelSection, env: dict[str, str] | None = None) -> None:
        import anthropic

        env = dict(os.environ if env is None else env)
        self._config = config
        self.name = config.name
        if config.provider in ("bedrock", "vertex"):
            self._client = cloud_client(config, env)
            return
        key_env = config.api_key_env or "ANTHROPIC_API_KEY"
        key = env.get(key_env)
        if not key:
            raise ConfigError(f"environment variable {key_env} is not set")
        if key.startswith("sk-") and not key.startswith("sk-ant-") and config.base_url is None:
            raise ConfigError(f"{key_env} does not look like an Anthropic key; refusing to send it")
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
        budget = THINKING_BUDGET.get(self._config.effort or "")
        if budget:
            # Extended thinking needs room for both the thinking and the answer.
            params["thinking"] = {"type": "enabled", "budget_tokens": budget}
            params["max_tokens"] = max(params["max_tokens"], budget + 4096)
            params.pop("temperature", None)

        async with self._client.messages.stream(**params) as stream:
            async for event in stream:
                if event.type == "content_block_delta" and event.delta.type == "text_delta":
                    yield TextDelta(event.delta.text)
            final = await stream.get_final_message()

        blocks: list[dict[str, Any]] = []
        for block in final.content:
            if block.type == "text":
                blocks.append({"type": "text", "text": block.text})
            elif block.type == "thinking":
                # Kept verbatim (with its signature): the API wants it back during tool use.
                blocks.append(
                    {"type": "thinking", "thinking": block.thinking, "signature": block.signature}
                )
            elif block.type == "redacted_thinking":
                blocks.append({"type": "redacted_thinking", "data": block.data})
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

