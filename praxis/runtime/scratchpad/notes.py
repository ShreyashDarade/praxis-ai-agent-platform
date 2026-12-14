"""A persistent, human-editable scratchpad: `.praxis/scratchpad.md`.

    # Scratchpad
    ## Objectives
    - ship the billing export
    ## Pending tasks
    - [ ] add retries
    - [x] write the CSV writer

Each `## Section` holds `- ` bullet items (pending tasks use `- [ ]` / `- [x]`).
Anything else a person writes inside a section (paragraphs, sub-bullets, code)
is kept verbatim: the agent edits items, never your prose. Writes are atomic, and
adding an item that is already there (ignoring case and spacing) is a no-op, so
repeated sessions do not pile up duplicates.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from pathlib import Path

from praxis.runtime.config.schema import ScratchpadSection
from praxis.runtime.kernel.errors import RuntimeFault
from praxis.runtime.kernel.fs import atomic_write

_HEADING = re.compile(r"^##\s+(.+?)\s*$")
_ITEM = re.compile(r"^- (?:\[(?P<done>[ xX])\] )?(?P<text>.+)$")
TASKS = "Pending tasks"
SUMMARIES = "Session summaries"


class ScratchpadError(RuntimeFault):
    pass


def _norm(text: str) -> str:
    return " ".join(text.lower().split())


@dataclass
class _Section:
    name: str
    lines: list[str] = field(default_factory=list)  # raw lines, items and free text alike

    def items(self) -> list[tuple[int, bool | None, str]]:
        """(line index, done-flag or None, text) for every bullet item."""
        out = []
        for i, line in enumerate(self.lines):
            m = _ITEM.match(line)
            if m:
                done = None if m.group("done") is None else m.group("done").lower() == "x"
                out.append((i, done, m.group("text").strip()))
        return out


class ProjectScratchpad:
    def __init__(self, project: Path, config: ScratchpadSection) -> None:
        path = Path(config.path).expanduser()
        self.path = path if path.is_absolute() else (project / path)
        self.config = config

    # -- parsing --------------------------------------------------------- #

    def _load(self) -> tuple[list[str], dict[str, _Section]]:
        preamble: list[str] = []
        sections: dict[str, _Section] = {}
        current: _Section | None = None
        if self.path.is_file():
            for line in self.path.read_text(encoding="utf-8", errors="replace").splitlines():
                m = _HEADING.match(line)
                if m:
                    current = sections.setdefault(m.group(1), _Section(m.group(1)))
                elif current is None:
                    preamble.append(line)
                else:
                    current.lines.append(line)
        for name in self.config.sections:
            sections.setdefault(name, _Section(name))
        return preamble or ["# Scratchpad", ""], sections

    def _save(self, preamble: list[str], sections: dict[str, _Section]) -> None:
        order = list(self.config.sections) + [n for n in sections if n not in self.config.sections]
        out = list(preamble)
        for name in order:
            body = [ln for ln in sections[name].lines]
            while body and not body[-1].strip():
                body.pop()
            out += [f"## {name}", *body, ""]
        atomic_write(self.path, ("\n".join(out).rstrip() + "\n").encode("utf-8"))

    def _section(self, sections: dict[str, _Section], name: str) -> _Section:
        match = next((s for s in sections.values() if s.name.lower() == name.strip().lower()), None)
        if match is None:
            known = ", ".join(sections)
            raise ScratchpadError(f"unknown section '{name}' (sections: {known})")
        return match

    def _clean(self, text: str) -> str:
        text = " ".join(str(text).split())
        if not text:
            raise ScratchpadError("note text must not be empty")
        if len(text) > self.config.max_item_chars:
            raise ScratchpadError(f"note is longer than {self.config.max_item_chars} characters")
        return text

    # -- operations -------------------------------------------------------- #

    def sections(self) -> dict[str, list[tuple[bool | None, str]]]:
        _, sections = self._load()
        return {name: [(d, t) for _, d, t in sec.items()] for name, sec in sections.items()}

    def add(self, section: str, text: str) -> bool:
        """Adds an item; returns False (and changes nothing) if it is already there."""
        preamble, sections = self._load()
        sec = self._section(sections, section)
        text = self._clean(text)
        if any(_norm(t) == _norm(text) for _, _, t in sec.items()):
            return False
        if len(sec.items()) >= self.config.max_items_per_section:
            raise ScratchpadError(
                f"section '{sec.name}' is full ({self.config.max_items_per_section} items)"
            )
        sec.lines.append(f"- [ ] {text}" if sec.name == TASKS else f"- {text}")
        self._save(preamble, sections)
        return True

    def _locate(self, section: str, index: int):
        preamble, sections = self._load()
        sec = self._section(sections, section)
        items = sec.items()
        if not 1 <= index <= len(items):
            raise ScratchpadError(
                f"'{sec.name}' has {len(items)} item(s); index {index} is out of range"
            )
        return preamble, sections, sec, items[index - 1]

    def update(self, section: str, index: int, text: str) -> None:
        preamble, sections, sec, (line, done, _) = self._locate(section, index)
        text = self._clean(text)
        sec.lines[line] = f"- [{'x' if done else ' '}] {text}" if done is not None else f"- {text}"
        self._save(preamble, sections)

    def remove(self, section: str, index: int) -> str:
        preamble, sections, sec, (line, _, text) = self._locate(section, index)
        del sec.lines[line]
        self._save(preamble, sections)
        return text

    def set_done(self, index: int, done: bool = True) -> str:
        preamble, sections, sec, (line, _, text) = self._locate(TASKS, index)
        sec.lines[line] = f"- [{'x' if done else ' '}] {text}"
        self._save(preamble, sections)
        return text

    def sync_tasks(self, todos: list[dict]) -> None:
        """Mirror the agent's todo list into Pending tasks, keeping hand-written prose."""
        preamble, sections = self._load()
        sec = self._section(sections, TASKS)
        keep = [ln for ln in sec.lines if not _ITEM.match(ln)]
        items = [
            f"- [{'x' if t.get('status') == 'completed' else ' '}] "
            f"{self._clean(t.get('content', ''))}"
            for t in todos
            if str(t.get("content", "")).strip()
        ]
        sec.lines = items + keep
        self._save(preamble, sections)

    def record(self, section: str, text: str) -> bool:
        """`add` with a date stamp, used by automatic updates."""
        return self.add(section, f"{time.strftime('%Y-%m-%d')}: {text}")

    # -- views ----------------------------------------------------------------- #

    def render(self) -> str:
        return (
            self.path.read_text(encoding="utf-8")
            if self.path.is_file()
            else "(scratchpad is empty)"
        )

    def prompt_view(self, *, include_latest_summary: bool) -> str:
        """A compact view for the system prompt; '' if there is nothing to show.

        Session summaries are omitted while a conversation is running (its own
        compacted history already carries them); a fresh session gets the latest
        one, which is how work continues after a restart.
        """
        parts: list[str] = []
        for name, items in self.sections().items():
            if not items:
                continue
            if name == SUMMARIES:
                if include_latest_summary:
                    parts.append(f"{name} (latest):\n- {items[-1][1]}")
                continue
            if name == TASKS:
                lines = [f"- [{'x' if d else ' '}] {t}" for d, t in items if not d]
                if not lines:
                    continue
            else:
                lines = [f"- {t}" for _, t in items[-15:]]
            parts.append(f"{name}:\n" + "\n".join(lines))
        text = "\n\n".join(parts)
        limit = self.config.max_prompt_chars
        return (
            text
            if len(text) <= limit
            else text[:limit] + "\n... [scratchpad truncated; read it with the scratchpad tool]"
        )
