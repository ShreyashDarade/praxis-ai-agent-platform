"""glob and grep over the workspace.

Pattern matching is wcmatch's (`**` matches zero or more directories, so
`**/*.py` also finds top-level files; braces `*.{ts,tsx}`; a pattern with
no `/` matches the file name at any depth). The walk honours the
project's `.gitignore` files through pathspec, with git's own matching
rules, including nested `.gitignore` files and negations.
"""

from __future__ import annotations

import asyncio
import os
import re
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from pathspec import GitIgnoreSpec
from wcmatch import glob as wglob

from praxis.runtime.kernel.types import ToolOutput
from praxis.runtime.tools.base import Category, Tool, ToolContext, register_tool

# Skipped even without a .gitignore: never useful to search, often huge.
_SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", ".mypy_cache", ".ruff_cache"}
_MAX_LINE = 5000  # lines longer than this are cut before matching (bounds regex cost)
_GLOB_FLAGS = wglob.GLOBSTAR | wglob.BRACE | wglob.DOTGLOB | wglob.MATCHBASE


def glob_matches(relative: str, pattern: str) -> bool:
    return wglob.globmatch(relative, pattern, flags=_GLOB_FLAGS)


def _load_ignore(directory: Path) -> GitIgnoreSpec | None:
    path = directory / ".gitignore"
    try:
        return GitIgnoreSpec.from_lines(
            path.read_text(encoding="utf-8", errors="replace").splitlines()
        )
    except OSError:
        return None


def _walk(root: Path, budget: int, *, gitignore: bool = True) -> Iterator[Path]:
    """Files under `root`, sorted, at most `budget`, minus ignored ones."""
    specs: list[tuple[Path, GitIgnoreSpec]] = []
    if gitignore:
        # .gitignore files above `root` (up to the repository top) apply too.
        for parent in [root, *root.parents]:
            if (spec := _load_ignore(parent)) is not None:
                specs.append((parent, spec))
            if (parent / ".git").exists():
                break

    def ignored(path: Path, is_dir: bool) -> bool:
        for base, spec in specs:
            if base == path or not path.is_relative_to(base):
                continue
            relative = path.relative_to(base).as_posix() + ("/" if is_dir else "")
            if spec.match_file(relative):
                return True
        return False

    seen = 0
    for dirpath, dirs, files in os.walk(root, followlinks=False):
        here = Path(dirpath)
        if gitignore and here != root and (spec := _load_ignore(here)) is not None:
            specs.append((here, spec))
        dirs[:] = sorted(
            d for d in dirs if d not in _SKIP_DIRS and not ignored(here / d, is_dir=True)
        )
        for name in sorted(files):
            path = here / name
            if gitignore and ignored(path, is_dir=False):
                continue
            seen += 1
            if seen > budget:
                return
            yield path


def _bad_pattern(pattern: str) -> str | None:
    if not pattern.strip():
        return "pattern must not be empty"
    if (
        pattern.startswith(("/", "\\"))
        or re.match(r"^[A-Za-z]:", pattern)
        or ".." in pattern.split("/")
    ):
        return "pattern must be relative and must not contain '..'; use the 'path' argument"
    return None


@register_tool
class Glob(Tool):
    name = "glob"
    category = Category.READ
    description = "Find files by glob pattern (e.g. '**/*.py'), newest first."
    input_schema = {
        "type": "object",
        "properties": {"pattern": {"type": "string"}, "path": {"type": "string"}},
        "required": ["pattern"],
    }

    def match_target(self, args: dict[str, Any]) -> str:
        return str(args.get("path") or args.get("pattern", ""))

    def paths(self, args: dict[str, Any]) -> list[str]:
        return [str(args["path"])] if args.get("path") else []

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
        if problem := _bad_pattern(str(args["pattern"])):
            return ToolOutput(problem, is_error=True)
        root = ctx.resolve(args.get("path") or ".")
        if not root.is_dir():
            return ToolOutput(f"not a directory: {root}", is_error=True)
        pattern = args["pattern"].replace("\\", "/")
        budget = ctx.settings.tools.glob_max_files

        gitignore = ctx.settings.tools.respect_gitignore

        def scan() -> tuple[list[tuple[float, Path]], bool]:
            hits, walked = [], 0
            for p in _walk(root, budget, gitignore=gitignore):
                walked += 1
                if glob_matches(p.relative_to(root).as_posix(), pattern):
                    try:
                        hits.append((p.stat().st_mtime, p))
                    except OSError:
                        continue
            return hits, walked >= budget

        hits, truncated = await asyncio.to_thread(scan)
        hits.sort(key=lambda item: item[0], reverse=True)
        shown = [str(p) for _, p in hits[:500]]
        text = "\n".join(shown) or "no files matched"
        if len(hits) > len(shown):
            text += f"\n... and {len(hits) - len(shown)} more"
        if truncated:
            text += f"\n[stopped after scanning {budget:,} files; narrow the path]"
        return ToolOutput(text, metadata={"count": len(hits)})


@register_tool
class Grep(Tool):
    name = "grep"
    category = Category.READ
    description = "Search file contents with a regular expression. Returns path:line:text."
    input_schema = {
        "type": "object",
        "properties": {
            "pattern": {"type": "string"},
            "path": {"type": "string", "description": "directory or file; default working dir"},
            "glob": {"type": "string", "description": "only files matching, e.g. '*.py'"},
            "case_insensitive": {"type": "boolean"},
        },
        "required": ["pattern"],
    }

    def match_target(self, args: dict[str, Any]) -> str:
        return str(args.get("path") or "")

    def paths(self, args: dict[str, Any]) -> list[str]:
        return [str(args["path"])] if args.get("path") else []

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
        cfg = ctx.settings.tools
        if not str(args["pattern"]):
            return ToolOutput("pattern must not be empty", is_error=True)
        try:
            regex = re.compile(
                args["pattern"], re.IGNORECASE if args.get("case_insensitive") else 0
            )
        except re.error as exc:
            return ToolOutput(f"invalid regular expression: {exc}", is_error=True)
        root = ctx.resolve(args.get("path") or ".")
        if not root.exists():
            return ToolOutput(f"no such path: {root}", is_error=True)
        name_filter = args.get("glob")
        deadline = time.monotonic() + cfg.grep_timeout_seconds

        def search() -> tuple[list[str], str]:
            out: list[str] = []
            files = (
                [root]
                if root.is_file()
                else _walk(root, cfg.glob_max_files, gitignore=cfg.respect_gitignore)
            )
            skipped = 0
            for path in files:
                if time.monotonic() > deadline:
                    return (
                        out,
                        f"[stopped after {cfg.grep_timeout_seconds:.0f}s; narrow the search]",
                    )
                rel = path.name if root.is_file() else path.relative_to(root).as_posix()
                if name_filter and not glob_matches(rel, name_filter):
                    continue
                try:
                    if path.stat().st_size > cfg.grep_max_file_bytes:
                        skipped += 1
                        continue
                    data = path.read_bytes()
                except OSError:
                    continue
                if b"\x00" in data[:8192]:
                    continue
                for number, line in enumerate(data.decode("utf-8", "replace").splitlines(), 1):
                    if regex.search(line[:_MAX_LINE]):
                        out.append(f"{path}:{number}:{line[:300]}")
                        if len(out) >= cfg.grep_max_results:
                            return out, f"[stopped at {cfg.grep_max_results} results]"
            return out, (f"[{skipped} large file(s) skipped]" if skipped else "")

        hits, note = await asyncio.to_thread(search)
        text = "\n".join(hits) or "no matches"
        return ToolOutput(text + (f"\n{note}" if note else ""))
