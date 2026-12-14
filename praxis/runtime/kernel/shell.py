"""Cross-platform subprocess helpers shared by bash, hooks and background tasks."""

from __future__ import annotations

import asyncio
import contextlib
import os
import shutil
import signal
import subprocess
import sys
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

import psutil

_WINDOWS = sys.platform == "win32"


def resolve_shell(preference: str = "auto") -> list[str]:
    """argv prefix that runs one command string, e.g. ["bash", "-c"]."""
    if preference not in ("auto", ""):
        named = {"powershell": ["powershell", "-NoProfile", "-Command"], "cmd": ["cmd", "/c"]}
        if preference in named:
            return named[preference]
        return [shutil.which(preference) or preference, "-c"]
    # Prefer a real POSIX shell (Git Bash on Windows) so one command syntax works everywhere.
    for candidate in ("bash", "sh"):
        found = shutil.which(candidate)
        if found and not (_WINDOWS and "system32" in found.lower()):  # skip WSL's bash stub
            return [found, "-c"]
    return ["cmd", "/c"] if _WINDOWS else ["sh", "-c"]


@dataclass
class ShellResult:
    exit_code: int
    output: str
    timed_out: bool = False


def _popen_kwargs() -> dict:
    return (
        {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
        if _WINDOWS
        else {"start_new_session": True}
    )


async def start_process(
    command: str,
    *,
    cwd: Path,
    env: Mapping[str, str] | None = None,
    shell: str = "auto",
    stdin: int | None = asyncio.subprocess.DEVNULL,
    stdout=asyncio.subprocess.PIPE,
    stderr=asyncio.subprocess.STDOUT,
) -> asyncio.subprocess.Process:
    prefix = resolve_shell(shell)
    common = {
        "cwd": str(cwd),
        "env": dict(env) if env is not None else None,
        "stdin": stdin,
        "stdout": stdout,
        "stderr": stderr,
        **_popen_kwargs(),
    }
    if _WINDOWS and prefix == ["cmd", "/c"]:
        # cmd.exe does its own command-line parsing: passing the command as an
        # argv element would make Python escape its quotes as \" (which cmd does
        # not understand, so `"C:\Program Files\x.exe" "a b"` breaks). The
        # shell form hands cmd the command line exactly as written (COMSPEC /c).
        return await asyncio.create_subprocess_shell(command, **common)
    return await asyncio.create_subprocess_exec(*prefix, command, **common)


def kill_tree(process: asyncio.subprocess.Process, *, wait_seconds: float = 3.0) -> None:
    """Kills a process and every descendant, on every platform, via psutil.

    Descendants are listed *before* the parent dies (afterwards they would be
    re-parented and unreachable), then all are killed and reaped. On POSIX
    the process group is also killed, which catches a grandchild that
    double-forked away from the tree but stayed in the group.
    """
    if process.returncode is not None:
        return
    try:
        root = psutil.Process(process.pid)
        family = [*root.children(recursive=True), root]
    except psutil.Error:
        family = []
    for member in family:
        with contextlib.suppress(psutil.Error):
            member.kill()
    if not _WINDOWS:
        with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
            os.killpg(os.getpgid(process.pid), signal.SIGKILL)
    psutil.wait_procs(family, timeout=wait_seconds)


def _discard(handle) -> None:
    if handle is None:
        return
    name = handle.name
    with contextlib.suppress(OSError):
        handle.close()
    with contextlib.suppress(OSError):
        os.unlink(name)


async def _drain(process: asyncio.subprocess.Process, limit: int) -> tuple[bytes, bytes, int]:
    """Reads stdout to EOF keeping only the first and last `limit` bytes (bounded memory)."""
    head = bytearray()
    tail = bytearray()
    total = 0
    assert process.stdout is not None
    while chunk := await process.stdout.read(65536):
        total += len(chunk)
        if len(head) < limit:
            head += chunk[: limit - len(head)]
        tail += chunk
        if len(tail) > limit:
            del tail[: len(tail) - limit]
    return bytes(head), bytes(tail), total


async def run_command(
    command: str,
    *,
    cwd: Path,
    env: Mapping[str, str] | None = None,
    shell: str = "auto",
    timeout: float = 120,
    stdin_data: bytes | None = None,
    max_chars: int = 30_000,
) -> ShellResult:
    """Runs a command to completion.

    Guarantees: the whole process tree is killed on timeout AND on cancellation
    (so an interrupted turn never leaks a running command); memory is bounded
    however much the command prints; undecodable bytes never raise.
    """
    if not cwd.is_dir():
        return ShellResult(-1, f"working directory does not exist: {cwd}")

    # stdin goes through a temp FILE, not a pipe: a command that exits without
    # reading its input would otherwise raise BrokenPipe inside asyncio's transport.
    stdin_file = None
    if stdin_data is not None:
        stdin_file = tempfile.NamedTemporaryFile(prefix="praxis-stdin-", delete=False)  # noqa: SIM115
        stdin_file.write(stdin_data)
        stdin_file.flush()
        stdin_file.seek(0)
    try:
        process = await start_process(
            command,
            cwd=cwd,
            env=env,
            shell=shell,
            stdin=stdin_file if stdin_file is not None else asyncio.subprocess.DEVNULL,
        )
    except (OSError, ValueError) as exc:
        _discard(stdin_file)
        return ShellResult(-1, f"could not start the shell: {exc}")

    limit = max(1, max_chars // 2)
    try:
        head, tail, total = await asyncio.wait_for(_drain(process, limit), timeout=timeout)
        await asyncio.wait_for(process.wait(), timeout=5)
    except TimeoutError:
        kill_tree(process)
        return ShellResult(-1, "", timed_out=True)
    except asyncio.CancelledError:
        kill_tree(process)
        raise
    finally:
        if process.returncode is None:
            kill_tree(process)
        _discard(stdin_file)

    if total <= 2 * limit:
        raw = (head + tail)[:total] if total <= limit else head + tail[-(total - limit) :]
        text = raw.decode("utf-8", errors="replace")
    else:
        omitted = total - len(head) - len(tail)
        text = (
            head.decode("utf-8", errors="replace")
            + f"\n... [{omitted:,} bytes omitted] ...\n"
            + tail.decode("utf-8", errors="replace")
        )
    return ShellResult(process.returncode if process.returncode is not None else -1, text)
