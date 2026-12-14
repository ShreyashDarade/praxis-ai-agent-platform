"""Non-interactive runs: `praxis code -p "..." --output-format text|json|stream-json`."""

from __future__ import annotations

import json
import sys

from praxis.runtime.agent import Agent
from praxis.runtime.cli.render import Renderer


async def run_headless(agent: Agent, prompt: str, output_format: str = "text") -> int:
    renderer = Renderer(color=False)
    final, errors, events = "", [], []
    async for event in agent.handle_input(prompt):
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
    if output_format == "json":
        u = agent.session.usage
        sys.stdout.write(
            json.dumps(
                {
                    "result": final,
                    "is_error": bool(errors),
                    "errors": errors,
                    "session_id": agent.session.id,
                    "usage": {"input_tokens": u.input_tokens, "output_tokens": u.output_tokens},
                    "num_events": len(events),
                }
            )
            + "\n"
        )
    await agent.close()
    return 1 if errors else 0
