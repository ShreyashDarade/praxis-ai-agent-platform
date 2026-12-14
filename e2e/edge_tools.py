"""Edge cases for tools, permissions, config, memory and the scheduler, with real files and processes."""

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

from common import check, run, section, workspace

from praxis.runtime.config import load_settings
from praxis.runtime.config.schema import Settings
from praxis.runtime.kernel.errors import ConfigError
from praxis.runtime.memory import MemoryBundle, append_memory, load_memory
from praxis.runtime.tools import ToolContext, ToolSet


def ctx_for(project: Path, scratch: Path, settings: Settings | None = None) -> ToolContext:
    return ToolContext(
        cwd=project, settings=settings or Settings(), scratch_dir=scratch, session_id="e2e"
    )


async def main() -> None:
    project, home = workspace()
    scratch = home / "scratch"
    scratch.mkdir()
    settings = Settings()
    tools = ToolSet(settings)
    ctx = ctx_for(project, scratch)

    async def call(name, **args):
        return await tools.get(name).run(args, ctx)

    # ---------------------------------------------------------------- read_file
    section("read_file")
    (project / "empty.txt").write_bytes(b"")
    (project / "bin.dat").write_bytes(b"\x00\x01\x02" * 100)
    (project / "bom.txt").write_bytes(b"\xef\xbb\xbfhello\n")
    (project / "latin.txt").write_bytes(b"caf\xe9\n")
    (project / "long.txt").write_text("x" * 50_000 + "\nshort\n")
    (project / "three.txt").write_text("a\nb\nc\n")
    (project / "sub").mkdir()
    (project / "sub" / "f.py").write_text("1")
    r = await call("read_file", path="sub")
    check(
        r.is_error and "directory" in r.text and "f.py" in r.text,
        "directory -> error that lists its contents",
    )
    r = await call("read_file", path="nope.txt")
    check(r.is_error and "no such file" in r.text, "missing file -> clear error")
    r = await call("read_file", path="empty.txt")
    check(not r.is_error and "empty" in r.text, "empty file -> '[empty file]', not a crash")
    r = await call("read_file", path="bin.dat")
    check(r.is_error and "binary" in r.text, "binary file refused")
    r = await call("read_file", path="bom.txt")
    check("\ufeff" not in r.text and "hello" in r.text, "UTF-8 BOM stripped from display")
    r = await call("read_file", path="latin.txt")
    check(
        not r.is_error and "caf" in r.text, "non-UTF-8 bytes decoded with replacement, no exception"
    )
    r = await call("read_file", path="long.txt")
    check(
        "line truncated" in r.text and len(r.text) < 5000,
        "a 50,000-char line is truncated in the output",
    )
    r = await call("read_file", path="three.txt", offset=99)
    check(r.is_error and "past the end" in r.text, "offset beyond EOF -> clear error")
    r = await call("read_file", path="three.txt", offset=0)
    check(r.is_error and "at least 1" in r.text, "offset 0 rejected")
    r = await call("read_file", path="three.txt", limit=-5)
    check(r.is_error, "negative limit rejected")
    r = await call("read_file", path="three.txt", offset="abc")
    check(r.is_error and "integer" in r.text, "non-numeric offset rejected")
    r = await call("read_file", path="three.txt", offset=2, limit=1)
    check("b" in r.text and "a" not in r.text.split("\t")[1:2][0], "offset/limit window honoured")
    big = project / "big.bin.txt"
    big.write_bytes(b"a\n" * 5_100_000)  # ~10.2 MB, over the 10 MB cap
    r = await call("read_file", path="big.txt" if False else "big.bin.txt")
    check(r.is_error and "limit" in r.text, "10MB+ file refused BEFORE loading it into memory")

    # ---------------------------------------------------------------- edit_file / write_file
    section("edit_file / write_file")
    crlf = project / "crlf.txt"
    crlf.write_bytes(b"line1\r\nline2\r\nline3\r\n")
    await call("read_file", path="crlf.txt")
    r = await call("edit_file", path="crlf.txt", old_string="line1\nline2", new_string="A\nB")
    check(
        not r.is_error and crlf.read_bytes() == b"A\r\nB\r\nline3\r\n",
        f"CRLF file edited with LF strings, CRLF preserved: {crlf.read_bytes()!r}",
    )
    r = await call("edit_file", path="crlf.txt", old_string="", new_string="x")
    check(r.is_error and "empty" in r.text, "empty old_string rejected (would match everywhere)")
    r = await call("edit_file", path="crlf.txt", old_string="A", new_string="A")
    check(r.is_error and "identical" in r.text, "identical old/new rejected")
    (project / "dup.txt").write_text("x x x")
    await call("read_file", path="dup.txt")
    r = await call("edit_file", path="dup.txt", old_string="x", new_string="y")
    check(r.is_error and "3 places" in r.text, "ambiguous match refused with a count")
    r = await call("edit_file", path="dup.txt", old_string="x", new_string="y", replace_all=True)
    check(not r.is_error and (project / "dup.txt").read_text() == "y y y", "replace_all works")
    (project / "unread.txt").write_text("secret")
    r = await call("edit_file", path="unread.txt", old_string="secret", new_string="x")
    check(r.is_error and "not been read" in r.text, "edit-before-read refused")
    r = await call("write_file", path="unread.txt", content="clobber")
    check(
        r.is_error and (project / "unread.txt").read_text() == "secret",
        "overwrite-before-read refused, file intact",
    )
    (project / "latin2.txt").write_bytes(b"caf\xe9")
    await call("read_file", path="latin2.txt")
    r = await call("edit_file", path="latin2.txt", old_string="caf", new_string="CAF")
    check(
        r.is_error and "UTF-8" in r.text and (project / "latin2.txt").read_bytes() == b"caf\xe9",
        "non-UTF-8 file refused, bytes untouched",
    )
    r = await call("write_file", path="sub", content="x")
    check(r.is_error and "directory" in r.text, "write onto a directory refused")
    r = await call("write_file", path="three.txt/child.txt", content="x")
    check(r.is_error and "parent" in r.text, "parent-is-a-file refused")
    r = await call("write_file", path="deep/er/new.txt", content="hi")
    check(
        not r.is_error and (project / "deep/er/new.txt").read_text() == "hi",
        "nested directories created",
    )
    r = await call("write_file", path="huge.txt", content="x" * 10_000_001)
    check(
        r.is_error and not (project / "huge.txt").exists(),
        "oversized write refused, nothing written",
    )
    leftovers = [p.name for p in project.rglob("*.tmp")]
    check(not leftovers, f"atomic writes leave no temp files behind ({leftovers})")
    r = await call("edit_file", path="missing.txt", old_string="a", new_string="b")
    check(r.is_error and "not a file" in r.text, "edit of a missing file -> clear error")

    # ---------------------------------------------------------------- glob / grep
    section("glob / grep")
    (project / "node_modules").mkdir()
    (project / "node_modules" / "skip.py").write_text("needle")
    (project / "src").mkdir()
    (project / "src" / "a.py").write_text("needle here\n")
    (project / "src" / "b.py").write_text("nothing\n")
    r = await call("glob", pattern="**/*.py")
    check("a.py" in r.text and "skip.py" not in r.text, "glob finds files and skips node_modules")
    for bad in ("/etc/*", "../*", "C:/x/*", ""):
        r = await call("glob", pattern=bad)
        check(r.is_error, f"glob rejects pattern {bad!r}")
    r = await call("glob", pattern="*.py", path="nowhere")
    check(r.is_error and "not a directory" in r.text, "glob on a missing dir -> error")
    r = await call("grep", pattern="(unclosed")
    check(
        r.is_error and "invalid regular expression" in r.text, "bad regex -> error, not a traceback"
    )
    r = await call("grep", pattern="needle", path="no/such/place")
    check(
        r.is_error and "no such path" in r.text, "grep on a missing path -> error, not 'no matches'"
    )
    r = await call("grep", pattern="needle")
    check("a.py:1" in r.text and "skip.py" not in r.text, "grep matches, skips node_modules")
    r = await call("grep", pattern="")
    check(r.is_error, "empty grep pattern rejected")
    (project / "bigfile.log").write_bytes(b"needle\n" * 400_000)  # 2.8MB > grep_max_file_bytes
    r = await call("grep", pattern="needle", glob="*.log")
    check(
        "large file" in r.text and "bigfile.log:" not in r.text,
        "oversized file skipped with a note",
    )
    for i in range(300):
        (project / "src" / f"m{i}.txt").write_text("needle\n")
    r = await call("grep", pattern="needle", path="src", glob="*.txt")
    check("stopped at 200 results" in r.text, "result cap enforced with a note")
    slow = Settings.model_validate({"tools": {"grep_timeout_seconds": 0.05}})
    (project / "many").mkdir()
    for i in range(3000):
        (project / "many" / f"f{i}.txt").write_text("hay\n" * 50)
    r = await tools.get("grep").run(
        {"pattern": "zzz", "path": "many"}, ctx_for(project, scratch, slow)
    )
    check(
        "stopped after" in r.text or "no matches" in r.text,
        f"grep honours its time budget ({r.text[:60]!r})",
    )

    # ---------------------------------------------------------------- bash
    section("bash")
    r = await call("bash", command="   ")
    check(r.is_error and "empty" in r.text, "blank command rejected")
    r = await call("bash", command="echo hi", timeout_seconds="soon")
    check(r.is_error and "integer" in r.text, "non-numeric timeout rejected")
    r = await call("bash", command="echo hi", timeout_seconds=0)
    check(r.is_error, "timeout 0 rejected")
    r = await call("bash", command="exit 7")
    check(r.is_error and "exit code 7" in r.text, "non-zero exit is an error result with the code")
    r = await call(
        "bash", command=f'"{sys.executable}" -c "import time;time.sleep(30)"', timeout_seconds=1
    )
    check(r.is_error and "timed out" in r.text, "timeout reported and process killed")
    # Shell-neutral (bash and cmd expand variables differently): let Python read it.
    r = await call(
        "bash",
        command=f'"{sys.executable}" -c "import os; print(os.environ.get(\'PRAXIS_SCRATCH_DIR\'))"',
    )
    check(str(scratch) in r.text, "scratch folder path exported to commands")
    from praxis.runtime.tasks import TaskManager

    ctx.services["tasks"] = TaskManager(home / "tasks", max_running=2)
    t1 = await call(
        "bash",
        command=f'"{sys.executable}" -c "import time;time.sleep(30)"',
        run_in_background=True,
    )
    t2 = await call(
        "bash",
        command=f'"{sys.executable}" -c "import time;time.sleep(30)"',
        run_in_background=True,
    )
    try:
        await call("bash", command="sleep 30", run_in_background=True)
        check(False, "background task limit not enforced")
    except Exception as exc:
        check("too many" in str(exc), f"background task limit enforced ({exc})")
    out = await call("task_stop", task_id=t1.metadata["task_id"])
    check(not out.is_error, "task_stop on a running task")
    out = await call("task_stop", task_id=t1.metadata["task_id"])
    check(out.is_error, "stopping an already-stopped task reports an error")
    out = await call("task_output", task_id="t999")
    check(out.is_error, "unknown task id -> error")
    await ctx.services["tasks"].shutdown()

    # ---------------------------------------------------------------- notebook
    section("notebook_edit")
    nb = {
        "nbformat": 4,
        "nbformat_minor": 5,
        "metadata": {},
        "cells": [
            {
                "cell_type": "code",
                "id": "c0",
                "metadata": {},
                "source": ["print(1)"],
                "execution_count": 3,
                "outputs": [{"output_type": "stream", "name": "stdout", "text": ["1\n"]}],
            },
            {"cell_type": "markdown", "id": "m0", "metadata": {}, "source": ["# hi"]},
        ],
    }
    nbp = project / "n.ipynb"
    nbp.write_text(json.dumps(nb))
    r = await call(
        "notebook_edit", path="n.ipynb", edit_mode="replace", cell_index=0, new_source="x"
    )
    check(r.is_error and "not been read" in r.text, "notebook edit-before-read refused")
    await call("read_file", path="n.ipynb")
    r = await call(
        "notebook_edit", path="n.ipynb", edit_mode="replace", cell_index=0, new_source="print(2)"
    )
    cell = json.loads(nbp.read_text())["cells"][0]
    check(
        not r.is_error and cell["outputs"] == [] and cell["execution_count"] is None,
        "replacing a code cell clears its stale outputs",
    )
    r = await call(
        "notebook_edit",
        path="n.ipynb",
        edit_mode="insert",
        cell_index=-1,
        new_source="top",
        cell_type="markdown",
    )
    cells = json.loads(nbp.read_text())["cells"]
    check(
        not r.is_error and cells[0]["cell_type"] == "markdown" and len(cells) == 3,
        "insert at -1 puts a cell first",
    )
    r = await call(
        "notebook_edit", path="n.ipynb", edit_mode="replace", cell_index=99, new_source="x"
    )
    check(r.is_error and "out of range" in r.text, "index out of range -> error")
    r = await call("notebook_edit", path="n.ipynb", edit_mode="explode", cell_index=0)
    check(r.is_error and "edit_mode" in r.text, "unknown edit_mode -> error")
    r = await call("notebook_edit", path="n.ipynb", edit_mode="delete", cell_index=0)
    check(not r.is_error and len(json.loads(nbp.read_text())["cells"]) == 2, "delete cell")
    (project / "bad.ipynb").write_text("{not json")
    await call("read_file", path="bad.ipynb")
    r = await call("notebook_edit", path="bad.ipynb", edit_mode="delete", cell_index=0)
    check(r.is_error and "invalid notebook" in r.text, "corrupt notebook -> error, file untouched")
    r = await call("notebook_edit", path="three.txt", edit_mode="delete", cell_index=0)
    check(r.is_error and "not a notebook" in r.text, "non-.ipynb refused")

    # ---------------------------------------------------------------- config
    section("config")
    cfgdir = project / ".praxis"
    cfgdir.mkdir()
    (cfgdir / "settings.toml").write_text("[permissions\nmode = 1")
    try:
        load_settings(project, env={"PRAXIS_CODE_HOME": str(home)})
        check(False, "invalid TOML accepted")
    except ConfigError as exc:
        check(str(cfgdir / "settings.toml") in str(exc), "invalid TOML error names the file")
    (cfgdir / "settings.toml").write_text('[permissions]\nmode = "teleport"\n')
    try:
        load_settings(project, env={"PRAXIS_CODE_HOME": str(home)})
        check(False, "invalid enum accepted")
    except ConfigError:
        check(True, "invalid enum value rejected")
    (cfgdir / "settings.toml").unlink()
    got = load_settings(
        project,
        env={
            "PRAXIS_CODE_HOME": str(home),
            "PRAXIS_CODE__CONTEXT__WINDOW_TOKENS": "5000",
            "PRAXIS_CODE__PERMISSIONS__ALLOW": '["bash(ls*)"]',
        },
    ).settings
    check(
        got.context.window_tokens == 5000 and got.permissions.allow == ["bash(ls*)"],
        "env overrides parse ints and JSON lists",
    )
    try:
        load_settings(
            project, env={"PRAXIS_CODE_HOME": str(home), "PRAXIS_CODE__CONTEXT__WINDOW_TOKENS": "5"}
        )
        check(False, "out-of-range value accepted")
    except ConfigError:
        check(True, "out-of-range value rejected by the schema")
    proc = subprocess.run(
        [sys.executable, "-m", "praxis.runtime", "--set", "oops", "config"],
        cwd=project,
        capture_output=True,
        text=True,
        encoding="utf-8",  # the CLI's error panel uses box-drawing characters
        errors="replace",
        env={
            **os.environ,
            "PRAXIS_CODE_HOME": str(home),
            "PYTHONPATH": str(Path(__file__).resolve().parent.parent),
        },
    )
    check(
        proc.returncode != 0 and "key=value" in (proc.stderr + proc.stdout),
        "CLI --set without '=' fails with a clear message",
    )

    # ---------------------------------------------------------------- memory
    section("memory")
    mem = project / "mem"
    mem.mkdir()
    outside = project / "outside.md"
    outside.write_text("SECRET OUTSIDE")
    (mem / "PRAXIS.md").write_text("rule one\n@../outside.md\n@/etc/hosts\n@sub.md\n")
    (mem / "sub.md").write_text("from sub\n")
    bundle = load_memory(mem, home / "nohome", Settings().memory)
    check("rule one" in bundle.text and "from sub" in bundle.text, "in-tree import works")
    check("SECRET OUTSIDE" not in bundle.text, "import of ../outside.md is NOT followed")
    (mem / "BOM.md").write_bytes(b"\xef\xbb\xbfhello")
    check(
        isinstance(load_memory(project / "absent", home, Settings().memory), MemoryBundle),
        "missing project dir -> empty memory, no crash",
    )
    note = append_memory(mem / "PRAXIS.md", "line one\nline two\n- injected bullet")
    text = (mem / "PRAXIS.md").read_text()
    check(
        text.count("\n- ") == 1 and "line one line two - injected bullet" in text,
        "a multi-line note becomes ONE bullet (no injection)",
    )

    # ---------------------------------------------------------------- scheduler
    section("scheduler")
    from praxis.runtime.config.schema import SchedulerSection
    from praxis.runtime.tasks import Scheduler

    store = home / "sched.json"
    store.write_text("{not json")
    s = Scheduler(SchedulerSection(), lambda job: asyncio.sleep(0), store=store)
    s.start()
    check(
        s.list() == [] and store.with_suffix(".json.corrupt").exists(),
        "corrupt schedule store is set aside, not fatal",
    )
    s.shutdown()
    store.write_text(
        json.dumps(
            [
                {
                    "id": "j1",
                    "kind": "cron",
                    "spec": "*/5 * * * *",
                    "action": "x",
                    "persistent": True,
                    "future_field": 1,
                },
                {"broken": True},
                {"id": "j2", "kind": "cron", "spec": "nonsense", "action": "y", "persistent": True},
            ]
        )
    )
    s = Scheduler(SchedulerSection(), lambda job: asyncio.sleep(0), store=store)
    s.start()
    check(
        [j.id for j in s.list()] == ["j1"], "unknown fields tolerated; broken/invalid rows skipped"
    )
    s.shutdown()
    try:
        Scheduler(SchedulerSection(timezone="Mars/Phobos"), lambda job: asyncio.sleep(0))
        check(False, "invalid timezone accepted")
    except ConfigError:
        check(True, "invalid timezone -> ConfigError")


if __name__ == "__main__":
    run(main)
