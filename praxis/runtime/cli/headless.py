"""Non-interactive runs: `praxis code -p "..." --output-format text|json|stream-json`."""

from __future__ import annotations

import json
import sys

from praxis.runtime.agent import Agent
from praxis.runtime.cli.render import Renderer


def stream_json_prompts(raw: str) -> list[str]:
    """User messages from stream-json input: one JSON object per line."""
    prompts = []
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            data = json.loads(line)
        except json.JSONDecodeError:
            prompts.append(line)
            continue
        if isinstance(data, str):
            prompts.append(data)
            continue
        message = data.get("message", data)
        content = message.get("content", message.get("text", ""))
        if isinstance(content, list):
            content = "".join(c.get("text", "") for c in content if isinstance(c, dict))
        if content:
            prompts.append(str(content))
    return prompts


async def run_headless(
    agent: Agent,
    prompt: str,
    output_format: str = "text",
    *,
    input_format: str = "text",
    schema: dict | None = None,
) -> int:
    renderer = Renderer(color=False)
    final, errors, events = "", [], []
    prompts = stream_json_prompts(prompt) if input_format == "stream-json" else [prompt]
    if schema is not None:
        from praxis.runtime.agent import structured

        prompts[-1] = prompts[-1] + structured.instruction(schema)
    for one in prompts:
        async for event in agent.handle_input(one):
            final, errors = _consume(event, output_format, renderer, events, final, errors)
    structured_output = None
    if schema is not None:
        from praxis.runtime.agent import structured

        structured_output, problem = structured.parse(final, schema)
        if problem:
            errors.append(f"structured output: {problem}")
    if output_format == "json":
        u = agent.session.usage
        sys.stdout.write(
            json.dumps(
                {
                    "result": final,
                    "structured_output": structured_output,
                    "is_error": bool(errors),
                    "errors": errors,
                    "session_id": agent.session.id,
                    "usage": {"input_tokens": u.input_tokens, "output_tokens": u.output_tokens},
                    "num_events": len(events),
                }
            )
            + "\n"
        )
    elif schema is not None and output_format == "text" and structured_output is not None:
        sys.stdout.write(json.dumps(structured_output) + "\n")
    await agent.close()
    return 1 if errors else 0


def _consume(event, output_format, renderer, events, final, errors):
    if output_format == "stream-json":
        sys.stdout.write(event.to_json() + "\n")
        sys.stdout.flush()
    elif output_format == "text":
        renderer.show(event)
    else:
        events.append(event)
    if event.kind == "assistant_message" and event.data.get("text"):
        final = event.data["text"]
    if event.kind == "error":
        errors.append(event.data["message"])
    return final, errors
