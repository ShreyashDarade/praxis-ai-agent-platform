"""Line input for the REPL and permission prompts.

On a terminal, input is prompt_toolkit: persistent history (Up/Down,
Ctrl+R search), slash-command completion with each command's help text,
suggestions from history, and a prompt that can be cancelled cleanly when
a scheduled job fires (`input()` in a thread cannot be). Output written
while the prompt is shown is printed above it (`patch_stdout`).

When stdin is not a terminal (a pipe, a test harness), prompt_toolkit has
no console to draw on, so lines are read plainly from the stream.
"""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import IO, Protocol

from prompt_toolkit import PromptSession
from prompt_toolkit.auto_suggest import AutoSuggestFromHistory
from prompt_toolkit.completion import Completer, Completion
from prompt_toolkit.history import FileHistory, InMemoryHistory


class LineInput(Protocol):
    async def read(self, prompt: str, *, record: bool = True) -> str:
        """One line. Raises EOFError at end of input, KeyboardInterrupt on Ctrl+C."""
        ...


class SlashCompleter(Completer):
    """Completes `/command` names (with their help) at the start of the line."""

    def __init__(self, commands: Callable[[], Iterable[tuple[str, str, str]]]) -> None:
        self._commands = commands

    def get_completions(self, document, complete_event):
        text = document.text_before_cursor
        if not text.startswith("/") or " " in text:
            return
        typed = text[1:]
        for name, help_text, source in sorted(self._commands()):
            if name.startswith(typed):
                yield Completion(
                    "/" + name,
                    start_position=-len(text),
                    display_meta=f"{help_text} ({source})" if source != "built-in" else help_text,
                )


class TerminalInput:
    def __init__(
        self,
        *,
        history_file: Path | None = None,
        commands: Callable[[], Iterable[tuple[str, str, str]]] | None = None,
    ) -> None:
        if history_file is not None:
            history_file.parent.mkdir(parents=True, exist_ok=True)
        history = FileHistory(str(history_file)) if history_file else InMemoryHistory()
        self._main = PromptSession(
            history=history,
            completer=SlashCompleter(commands) if commands else None,
            auto_suggest=AutoSuggestFromHistory(),
            complete_while_typing=True,
        )
        # Answers to permission questions are not commands: keep them out of history.
        self._plain = PromptSession(history=InMemoryHistory())

    async def read(self, prompt: str, *, record: bool = True) -> str:
        session = self._main if record else self._plain
        return await session.prompt_async(prompt)


class StreamInput:
    """Reads lines from a non-interactive stream (no echo, no editing)."""

    def __init__(self, stream: IO[str] | None = None, out: IO[str] | None = None) -> None:
        self._stream = stream or sys.stdin
        self._out = out or sys.stdout

    async def read(self, prompt: str, *, record: bool = True) -> str:
        self._out.write(prompt)
        self._out.flush()
        line = await asyncio.to_thread(self._stream.readline)
        if line == "":
            raise EOFError
        return line.rstrip("\r\n")


def make_input(
    *,
    history_file: Path | None,
    commands: Callable[[], Iterable[tuple[str, str, str]]] | None,
    interactive: bool | None = None,
) -> LineInput:
    if interactive is None:
        interactive = sys.stdin.isatty() and sys.stdout.isatty()
    if interactive:
        return TerminalInput(history_file=history_file, commands=commands)
    return StreamInput()
