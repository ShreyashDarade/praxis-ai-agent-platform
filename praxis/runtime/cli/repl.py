"""The interactive terminal session (prompt_toolkit input, Rich output)."""

from __future__ import annotations

import asyncio
import contextlib
from pathlib import Path

from prompt_toolkit.patch_stdout import patch_stdout

from praxis.runtime.agent import Agent
from praxis.runtime.cli.prompter import TerminalPrompter
from praxis.runtime.cli.render import Renderer
from praxis.runtime.cli.terminal import LineInput, TerminalInput, make_input
from praxis.runtime.config.loader import runtime_home


async def run_repl(
    agent: Agent,
    *,
    banner: bool = True,
    line_input: LineInput | None = None,
    renderer: Renderer | None = None,
) -> None:
    s = agent.session
    ui = s.settings.ui
    renderer = renderer or Renderer(color=ui.color, tool_lines=ui.show_tool_output_lines)
    if line_input is None:
        home = runtime_home({"PRAXIS_CODE_HOME": s.settings.home} if s.settings.home else {})
        line_input = make_input(
            history_file=Path(home) / "history" if ui.history else None,
            commands=agent.commands.all_commands,
        )
    agent.prompter = TerminalPrompter(line_input, renderer)
    if banner:
        renderer.line(
            f"Praxis Code - {s.settings.model.provider}:{s.settings.model.name} - "
            f"mode {s.permissions.mode} - session {s.id}",
            "bold",
        )
        renderer.line(
            "Type a task, or /help for commands (Tab completes). "
            "Ctrl+C cancels a running turn; /exit or Ctrl+D quits.",
            "dim",
        )

    async def turn(line: str) -> bool:
        runner = asyncio.create_task(_consume(agent, line, renderer))
        try:
            return await runner
        except KeyboardInterrupt:
            agent.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await runner
            return False

    # On a terminal, anything printed while the prompt is up (a scheduled job, a
    # background task) goes above the prompt instead of through it. Piped input
    # has no prompt to protect, and the proxy would hide output on a redirected stdout.
    guard = (
        patch_stdout(raw=True)
        if isinstance(line_input, TerminalInput)
        else contextlib.nullcontext()
    )
    with guard:
        while True:
            reader = asyncio.create_task(line_input.read(ui.prompt))
            scheduled = asyncio.create_task(s.inbox.get())
            try:
                done, _ = await asyncio.wait(
                    {reader, scheduled}, return_when=asyncio.FIRST_COMPLETED
                )
            except KeyboardInterrupt:
                reader.cancel()
                scheduled.cancel()
                continue
            if scheduled in done:
                reader.cancel()  # prompt_toolkit prompts cancel cleanly
                with contextlib.suppress(asyncio.CancelledError, EOFError, KeyboardInterrupt):
                    await reader
                job_id, line = scheduled.result()
                agent.mark_inbox_consumed(job_id)
                renderer.line(f"[scheduled] {line}", "scheduled")
            else:
                scheduled.cancel()
                try:
                    line = reader.result().strip()
                except KeyboardInterrupt:
                    continue  # Ctrl+C at an empty prompt clears the line
                except EOFError:
                    break
            if not line:
                continue
            if await turn(line):
                break
    await agent.close()


async def _consume(agent: Agent, line: str, renderer: Renderer) -> bool:
    """Runs one input line; returns True when the user asked to exit."""
    wants_exit = False
    async for event in agent.handle_input(line):
        renderer.show(event)
        if event.kind == "exit":
            wants_exit = True
    return wants_exit
