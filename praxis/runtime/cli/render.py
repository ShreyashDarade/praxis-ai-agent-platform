"""Turns the event stream into terminal output with Rich. Shared by the REPL and `-p text`.

Rich decides whether the destination can show colour (a TTY, `NO_COLOR`,
`FORCE_COLOR`, Windows consoles), so piped output is plain text. Model
text streams through untouched; everything else is printed as Rich
`Text` objects, never as markup strings, so a tool output containing
`[red]` or `[/]` cannot restyle or break the terminal.
"""

from __future__ import annotations

from typing import IO

from rich.console import Console
from rich.text import Text

from praxis.runtime.kernel.types import Event

STYLES = {
    "tool": "cyan",
    "tool_output": "dim",
    "tool_error": "red",
    "notice": "yellow",
    "error": "bold red",
    "scheduled": "dim",
}


class Renderer:
    def __init__(
        self, *, color: bool = True, tool_lines: int = 12, out: IO[str] | None = None
    ) -> None:
        self.console = Console(
            file=out, no_color=not color, highlight=False, soft_wrap=True, emoji=False
        )
        self._lines = tool_lines
        self._streaming = False

    def line(self, text: str, style: str | None = None) -> None:
        self.console.print(Text(text, style=STYLES.get(style or "", style or "")))

    def show(self, event: Event) -> None:
        kind, d = event.kind, event.data
        if kind == "text_delta":
            self._streaming = True
            self.console.file.write(d["text"])
            self.console.file.flush()
            return
        if self._streaming:
            self.console.file.write("\n")
            self._streaming = False
        if kind == "tool_start":
            self.line(f"* {d['description']}", "tool")
        elif kind == "tool_result":
            lines = d["output"].splitlines()
            shown = lines[: self._lines]
            body = "\n".join("  " + ln for ln in shown)
            if len(lines) > len(shown):
                body += f"\n  ... {len(lines) - len(shown)} more lines"
            if body:
                self.line(body, "tool_error" if d["is_error"] else "tool_output")
        elif kind == "command_output":
            self.console.print(Text(d["text"]))
        elif kind == "mode_changed":
            self.line(f"[mode: {d['mode']}]", "notice")
        elif kind == "compacted":
            self.line(f"[compacted {d['before']} -> {d['after']} tokens]", "notice")
        elif kind in ("warning", "blocked"):
            self.line(f"[{kind}] {d.get('message') or d.get('reason')}", "notice")
        elif kind == "error":
            self.line(f"error: {d['message']}", "error")
        elif kind == "cancelled":
            self.line("[cancelled]", "notice")
