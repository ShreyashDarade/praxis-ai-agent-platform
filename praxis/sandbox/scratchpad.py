"""Per-task scratchpad: a small working directory a task's steps share.

A step can write inputs here, run code in the Docker sandbox with the
directory mounted at `/scratch`, and read back whatever the code produced.
It is scoped by tenant and task (`<root>/<tenant>/<task>/`), so one task
can never see another's files.

The directory is written to by untrusted code, so every path that comes
back out is treated as hostile:

- names are validated by pathvalidate against the rules of every
  platform: no absolute paths, `..`, NUL or other illegal characters,
  reserved device names (`CON`, `NUL`, ...), or `:` (on a Windows host
  `out.txt:x` writes an NTFS alternate data stream, invisible to
  `list()` and so to the size quota);
- a path is resolved and must still sit inside the scratchpad, which is
  what defeats a symlink the sandboxed code planted to point at a host
  file (`ln -s /etc/passwd out.txt`);
- listing skips symlinks and non-regular files;
- file size, file count and total size are capped.
"""

from __future__ import annotations

import os
import re
import shutil
from dataclasses import dataclass
from pathlib import Path

from pathvalidate import ValidationError as PathValidationError
from pathvalidate import validate_filepath

_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")

DEFAULT_MAX_FILE_BYTES = 1 * 1024 * 1024
DEFAULT_MAX_TOTAL_BYTES = 16 * 1024 * 1024
DEFAULT_MAX_FILES = 100


class ScratchpadError(ValueError):
    """A name, size or count the scratchpad refuses."""


@dataclass(frozen=True)
class ScratchFile:
    name: str
    size: int


class Scratchpad:
    def __init__(
        self,
        root: str | Path,
        tenant_id: str,
        task_id: str,
        *,
        max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
        max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES,
        max_files: int = DEFAULT_MAX_FILES,
    ) -> None:
        for label, value in (("tenant_id", tenant_id), ("task_id", task_id)):
            if not _SAFE_ID.match(value):
                raise ScratchpadError(f"unsafe {label} for a directory name: {value!r}")
        self.path = (Path(root) / tenant_id / task_id).resolve()
        self.max_file_bytes = max_file_bytes
        self.max_total_bytes = max_total_bytes
        self.max_files = max_files

    def ensure(self) -> Path:
        """Creates the directory; returns it (this is what gets mounted)."""
        self.path.mkdir(parents=True, exist_ok=True)
        if os.name != "nt":
            # The container runs as `nobody`, which must be able to write to
            # the bind mount. The directory sits under a private per-task
            # root, so widening only this one directory is the narrowest fix.
            self.path.chmod(0o777)
        return self.path

    def write(self, name: str, content: str | bytes) -> ScratchFile:
        data = content.encode("utf-8") if isinstance(content, str) else content
        target = self._resolve(name)
        if len(data) > self.max_file_bytes:
            raise ScratchpadError(f"{name!r} is {len(data)} bytes; limit is {self.max_file_bytes}")
        existing = self._existing_size(target)
        files = self.list()
        if existing is None and len(files) >= self.max_files:
            raise ScratchpadError(f"scratchpad already holds {self.max_files} files")
        if self.usage() - (existing or 0) + len(data) > self.max_total_bytes:
            raise ScratchpadError(f"scratchpad would exceed {self.max_total_bytes} bytes")
        self.ensure()
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        return ScratchFile(name, len(data))

    def read(self, name: str, *, max_bytes: int | None = None) -> bytes:
        target = self._resolve(name)
        if not target.is_file() or target.is_symlink():
            raise ScratchpadError(f"{name!r} is not a regular file in the scratchpad")
        limit = self.max_file_bytes if max_bytes is None else max_bytes
        with target.open("rb") as handle:
            return handle.read(limit)

    def list(self) -> list[ScratchFile]:
        """Regular files only, sorted; symlinks and special files are ignored."""
        if not self.path.is_dir():
            return []
        found: list[ScratchFile] = []
        for dirpath, _dirs, filenames in os.walk(self.path, followlinks=False):
            for filename in filenames:
                full = Path(dirpath) / filename
                if full.is_symlink() or not full.is_file():
                    continue
                relative = full.relative_to(self.path).as_posix()
                found.append(ScratchFile(relative, full.stat().st_size))
        return sorted(found, key=lambda f: f.name)

    def usage(self) -> int:
        return sum(f.size for f in self.list())

    def clear(self) -> None:
        shutil.rmtree(self.path, ignore_errors=True)

    # -- internals ---------------------------------------------------- #

    def _resolve(self, name: str) -> Path:
        if not name or name.startswith(("/", "\\")):
            raise ScratchpadError(f"invalid scratchpad file name: {name!r}")
        try:
            # "universal": a name must be valid on Windows, macOS and Linux
            # alike, whichever host the scratchpad happens to live on.
            validate_filepath(name, platform="universal")
        except PathValidationError as exc:
            raise ScratchpadError(
                f"invalid scratchpad file name {name!r}: {exc.reason.name}"
            ) from exc
        if ".." in Path(name.replace("\\", "/")).parts:
            raise ScratchpadError(f"invalid scratchpad file name: {name!r}")
        target = (self.path / name).resolve()
        if not target.is_relative_to(self.path):
            raise ScratchpadError(f"{name!r} resolves outside the scratchpad")
        return target

    @staticmethod
    def _existing_size(target: Path) -> int | None:
        return target.stat().st_size if target.is_file() and not target.is_symlink() else None
