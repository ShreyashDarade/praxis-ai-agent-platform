"""Filesystem helpers that tools share: bounded reads, atomic writes, safe path checks."""

from __future__ import annotations

import contextlib
import os
import tempfile
from pathlib import Path

from praxis.runtime.kernel.errors import ToolError


def read_bytes_limited(path: Path, max_bytes: int) -> bytes:
    """Reads a regular file, refusing anything larger than `max_bytes` BEFORE loading it."""
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise ToolError(f"cannot access {path}: {exc.strerror or exc}") from exc
    if size > max_bytes:
        raise ToolError(f"{path} is {size:,} bytes, over the {max_bytes:,} byte limit")
    try:
        return path.read_bytes()
    except OSError as exc:
        raise ToolError(f"cannot read {path}: {exc.strerror or exc}") from exc


def atomic_write(path: Path, data: bytes) -> None:
    """Writes via a temp file in the same folder, so a crash never leaves a half-written file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = path.stat().st_mode & 0o777 if path.exists() else None
    fd, temp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        if mode is not None:
            with contextlib.suppress(OSError):
                os.chmod(temp, mode)
        os.replace(temp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temp)
        raise


def dominant_newline(text: str) -> str:
    """'\\r\\n' if the text uses CRLF line endings, else '\\n'."""
    crlf = text.count("\r\n")
    lf = text.count("\n") - crlf
    return "\r\n" if crlf > lf else "\n"


def is_inside(path: Path, root: Path) -> bool:
    """True if `path` is `root` or below it. Case-insensitive where the OS is."""
    a, b = os.path.normcase(str(path)), os.path.normcase(str(root))
    return a == b or a.startswith(b.rstrip("\\/") + os.sep)


def as_posix_text(raw: str) -> str:
    """Forward-slash form of a path string, for rule matching that works on Windows too."""
    return raw.replace("\\", "/")

