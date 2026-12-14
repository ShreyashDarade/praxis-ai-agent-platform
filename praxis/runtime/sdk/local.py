from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from praxis.runtime.agent import build_agent
from praxis.runtime.config import load_settings
from praxis.runtime.kernel.types import Event
from praxis.runtime.models.base import ModelClient
from praxis.runtime.permissions import Prompter


async def query(
    prompt: str,
    *,
    cwd: str | Path | None = None,
    settings: dict[str, Any] | None = None,
    model: ModelClient | None = None,
    prompter: Prompter | None = None,
    mode: str | None = None,
) -> AsyncIterator[Event]:
    """Runs one prompt and yields events.

        async for event in query("add a docstring to utils.py", settings={"model": {...}}):
            if event.kind == "text_delta": print(event.data["text"], end="")

    The agent is always closed (background tasks stopped, hooks notified), even
    if the caller stops iterating early.
    """
    loaded = load_settings(cwd, overrides=settings)
    agent = await build_agent(loaded.settings, cwd, model=model, prompter=prompter, mode=mode)
    try:
        async for event in agent.handle_input(prompt):
            yield event
    finally:
        await agent.close()
