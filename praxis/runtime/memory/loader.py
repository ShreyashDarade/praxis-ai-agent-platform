"""Loads PRAXIS.md instructions, like a project README written for the agent.

Order (earlier = more general, later = more specific and so wins):
  1. user      <home>/PRAXIS.md
  2. ancestors PRAXIS.md in each parent directory, outermost first
  3. project   <cwd>/PRAXIS.md and <cwd>/.praxis/PRAXIS.md
  4. local     <cwd>/PRAXIS.local.md   (not committed)

A line `@relative/path.md` imports another file, up to `max_import_depth`
levels, with cycles ignored.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from praxis.runtime.config.schema import MemorySection
from praxis.runtime.kernel.fs import atomic_write, is_inside


@dataclass
class MemoryBundle:
    text: str = ""
    files: list[Path] = field(default_factory=list)


def _expand(
    path: Path, depth: int, max_depth: int, seen: set[Path], files: list[Path], roots: list[Path]
) -> str:
    resolved = path.resolve()
    if resolved in seen or not resolved.is_file():
        return ""
    if depth > 0 and not any(is_inside(resolved, root) for root in roots):
        return ""  # an import (e.g. `@/etc/passwd`) must stay inside the project or home
    seen.add(resolved)
    files.append(resolved)
    out: list[str] = []
    for line in resolved.read_text(encoding="utf-8", errors="replace").splitlines():
        stripped = line.strip()
        if (
            stripped.startswith("@")
            and len(stripped) > 1
            and " " not in stripped
            and depth < max_depth
        ):
            imported = _expand(
                resolved.parent / stripped[1:], depth + 1, max_depth, seen, files, roots
            )
            out.append(imported if imported else line)
        else:
            out.append(line)
    return "\n".join(out)


def load_memory(cwd: Path, home: Path, config: MemorySection) -> MemoryBundle:
    if not config.enabled:
        return MemoryBundle()
    cwd = cwd.resolve()
    candidates: list[Path] = [home / name for name in config.filenames]
    for parent in reversed(cwd.parents):
        candidates += [parent / name for name in config.filenames]
    for name in config.filenames:
        candidates += [cwd / name, cwd / ".praxis" / name]
        local = Path(name).with_suffix("").name + ".local" + Path(name).suffix
        candidates.append(cwd / local)

    seen: set[Path] = set()
    files: list[Path] = []
    parts: list[str] = []
    for path in candidates:
        # An import may reach files inside the importing file's own folder tree, or the
        # user's home folder: never `@/etc/passwd` or `@../../other-project/secrets`.
        roots = [home.resolve(), path.parent.resolve()]
        text = _expand(path, 0, config.max_import_depth, seen, files, roots).strip()
        if text:
            parts.append(f"# From {path}\n{text}")
    combined = "\n\n".join(parts)
    if len(combined) > config.max_chars:
        combined = combined[: config.max_chars] + "\n... [memory truncated]"
    return MemoryBundle(combined, files)


def append_memory(path: Path, note: str) -> Path:
    """Adds one bullet to a memory file, creating it if needed."""
    path.parent.mkdir(parents=True, exist_ok=True)
    existing = path.read_text(encoding="utf-8") if path.exists() else ""
    separator = "" if not existing or existing.endswith("\n") else "\n"
    note = " ".join(note.split())  # one bullet, never a multi-line injection into the file
    atomic_write(path, f"{existing}{separator}- {note}\n".encode())
    return path
