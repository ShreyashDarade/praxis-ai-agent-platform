from __future__ import annotations

from typing import Any

from praxis.runtime.kernel.errors import ToolError
from praxis.runtime.kernel.fs import atomic_write, dominant_newline, read_bytes_limited
from praxis.runtime.kernel.types import ToolOutput
from praxis.runtime.tools.base import Category, Tool, ToolContext, register_tool


def _read_set(ctx: ToolContext) -> set[str]:
    return ctx.services.setdefault("read_files", set())


def _looks_binary(data: bytes) -> bool:
    return b"\x00" in data[:8192]


def _int_arg(args: dict[str, Any], key: str, default: int, minimum: int = 1) -> int:
    raw = args.get(key)
    if raw is None:
        return default
    try:
        value = int(raw)
    except (TypeError, ValueError):
        raise ToolError(f"'{key}' must be an integer") from None
    if value < minimum:
        raise ToolError(f"'{key}' must be at least {minimum}")
    return value


@register_tool
class ReadFile(Tool):
    name = "read_file"
    category = Category.READ
    description = (
        "Read a text file. Returns numbered lines. Use offset/limit for large files. "
        "Always read a file before editing it."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "absolute or relative to the working dir"},
            "offset": {"type": "integer", "description": "1-based first line (default 1)"},
            "limit": {"type": "integer", "description": "maximum lines to return"},
        },
        "required": ["path"],
    }

    def match_target(self, args: dict[str, Any]) -> str:
        return str(args.get("path", ""))

    def paths(self, args: dict[str, Any]) -> list[str]:
        return [str(args.get("path", ""))]

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
        cfg = ctx.settings.tools
        try:
            offset = _int_arg(args, "offset", 1)
            limit = min(_int_arg(args, "limit", cfg.read_max_lines), cfg.read_max_lines)
            path = ctx.resolve(args["path"])
            if path.is_dir():
                names = sorted(p.name + ("/" if p.is_dir() else "") for p in path.iterdir())
                return ToolOutput(
                    f"{path} is a directory containing:\n" + "\n".join(names[:200]), is_error=True
                )
            if not path.exists():
                return ToolOutput(f"no such file: {path}", is_error=True)
            data = read_bytes_limited(path, cfg.max_file_bytes)
        except (ToolError, OSError) as exc:
            return ToolOutput(str(exc), is_error=True)
        if not data:
            _read_set(ctx).add(str(path))
            return ToolOutput("[empty file]")
        if _looks_binary(data):
            return ToolOutput(
                f"{path} looks binary ({len(data):,} bytes); not shown", is_error=True
            )

        text = data.decode("utf-8", errors="replace").lstrip("\ufeff")
        lines = text.splitlines()
        if offset > len(lines):
            return ToolOutput(
                f"offset {offset} is past the end of the file ({len(lines)} lines)", is_error=True
            )
        chunk = lines[offset - 1 : offset - 1 + limit]
        width = cfg.max_line_chars
        body = "\n".join(
            f"{offset + i:>6}\t{(ln if len(ln) <= width else ln[:width] + ' ...[line truncated]')}"
            for i, ln in enumerate(chunk)
        )
        if len(body) > cfg.read_max_chars:
            body = body[: cfg.read_max_chars] + "\n... [output truncated]"
        _read_set(ctx).add(str(path))
        end = offset + len(chunk) - 1
        return ToolOutput(
            f"{body}\n[lines {offset}-{end} of {len(lines)}]",
            metadata={"path": str(path), "lines": len(lines)},
        )


class _Mutating(Tool):
    category = Category.EDIT

    def match_target(self, args: dict[str, Any]) -> str:
        return str(args.get("path", ""))

    def paths(self, args: dict[str, Any]) -> list[str]:
        return [str(args.get("path", ""))]

    @staticmethod
    def _guard_read(path, ctx: ToolContext) -> str | None:
        if (
            ctx.settings.tools.require_read_before_edit
            and path.exists()
            and str(path) not in _read_set(ctx)
        ):
            return f"{path} exists but has not been read in this session; read it first"
        return None

    @staticmethod
    def _checkpoint(path, ctx: ToolContext) -> None:
        if ctx.checkpointer:
            ctx.checkpointer.snapshot(path)


@register_tool
class WriteFile(_Mutating):
    name = "write_file"
    description = "Create a file, or completely overwrite an existing one (read it first)."
    input_schema = {
        "type": "object",
        "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
        "required": ["path", "content"],
    }

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
        path = ctx.resolve(args["path"])
        data = args["content"].encode("utf-8")
        if path.is_dir():
            return ToolOutput(f"{path} is a directory", is_error=True)
        if any(p.is_file() for p in path.parents if p.exists()):
            return ToolOutput(f"a parent of {path} is a file, not a folder", is_error=True)
        if len(data) > ctx.settings.tools.max_file_bytes:
            return ToolOutput(f"content is {len(data):,} bytes, over the limit", is_error=True)
        if problem := self._guard_read(path, ctx):
            return ToolOutput(problem, is_error=True)
        try:
            self._checkpoint(path, ctx)
            atomic_write(path, data)
            if ctx.checkpointer and hasattr(ctx.checkpointer, "mark_written"):
                ctx.checkpointer.mark_written(path)
        except OSError as exc:
            return ToolOutput(f"could not write {path}: {exc.strerror or exc}", is_error=True)
        _read_set(ctx).add(str(path))
        return ToolOutput(f"wrote {len(data):,} bytes to {path}", metadata={"path": str(path)})


@register_tool
class EditFile(_Mutating):
    name = "edit_file"
    description = (
        "Replace an exact string in a file. old_string must match exactly once unless "
        "replace_all is true. Read the file first."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "path": {"type": "string"},
            "old_string": {"type": "string"},
            "new_string": {"type": "string"},
            "replace_all": {"type": "boolean"},
        },
        "required": ["path", "old_string", "new_string"],
    }

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
        path = ctx.resolve(args["path"])
        old, new = args["old_string"], args["new_string"]
        if not old:
            return ToolOutput("old_string must not be empty", is_error=True)
        if old == new:
            return ToolOutput("old_string and new_string are identical", is_error=True)
        if not path.is_file():
            return ToolOutput(f"not a file: {path}", is_error=True)
        if problem := self._guard_read(path, ctx):
            return ToolOutput(problem, is_error=True)
        try:
            raw = read_bytes_limited(path, ctx.settings.tools.max_file_bytes)
            text = raw.decode("utf-8")
        except ToolError as exc:
            return ToolOutput(str(exc), is_error=True)
        except UnicodeDecodeError:
            return ToolOutput(
                f"{path} is not valid UTF-8; refusing to edit it as text", is_error=True
            )

        # The model sees "\n" line endings; a CRLF file stores "\r\n". Match what the file uses.
        newline = dominant_newline(text)
        if newline == "\r\n":
            old = old.replace("\r\n", "\n").replace("\n", "\r\n")
            new = new.replace("\r\n", "\n").replace("\n", "\r\n")
        count = text.count(old)
        if count == 0:
            return ToolOutput(
                "old_string was not found in the file (check whitespace and "
                "indentation; read the file again)",
                is_error=True,
            )
        if count > 1 and not args.get("replace_all"):
            return ToolOutput(
                f"old_string matches {count} places; add surrounding context to "
                "make it unique, or set replace_all",
                is_error=True,
            )
        try:
            self._checkpoint(path, ctx)
            atomic_write(path, text.replace(old, new).encode("utf-8"))
            if ctx.checkpointer and hasattr(ctx.checkpointer, "mark_written"):
                ctx.checkpointer.mark_written(path)
        except OSError as exc:
            return ToolOutput(f"could not write {path}: {exc.strerror or exc}", is_error=True)
        return ToolOutput(
            f"edited {path} ({count} replacement{'s' if count != 1 else ''})",
            metadata={"path": str(path), "replacements": count},
        )
