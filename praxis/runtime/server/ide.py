"""The browser IDE served at GET /ide: file tree, editor, chat, terminal, tasks.

The page (static/ide.html) is a thin client of the public HTTP API; nothing in it
bypasses the API, so file saves and terminal commands go through the same hooks and
permission rules as the agent.
"""

from __future__ import annotations

from pathlib import Path

PAGE_PATH = Path(__file__).parent / "static" / "ide.html"


def page() -> str:
    return PAGE_PATH.read_text(encoding="utf-8")
