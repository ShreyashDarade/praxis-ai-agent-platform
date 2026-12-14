"""Engineering commands: /execute /test /lint /build /fix /terminal /notebook /browser
/search /git /stop /logs /plugins. Every tool they run goes through `Agent.invoke_tool`,
i.e. the same hooks, permission checks and checkpoints as a model tool call."""

from __future__ import annotations

import json
from pathlib import Path

from praxis.runtime.agent.commands.router import BUILTINS, CommandResult, command


def _detect(cwd: Path, kind: str) -> str | None:
    """A sensible default when `commands.<kind>` is not configured."""
    if kind == "test":
        if (
            (cwd / "pyproject.toml").exists()
            or (cwd / "pytest.ini").exists()
            or (cwd / "tests").is_dir()
        ):
            return "python -m pytest -q"
        if (cwd / "package.json").exists():
            return "npm test --silent"
        if (cwd / "go.mod").exists():
            return "go test ./..."
        if (cwd / "Cargo.toml").exists():
            return "cargo test"
    if kind == "lint":
        if (cwd / "pyproject.toml").exists():
            return "ruff check ."
        if (cwd / "package.json").exists():
            return "npm run lint --silent"
    if kind == "build":
        if (cwd / "package.json").exists():
            return "npm run build --silent"
        if (cwd / "go.mod").exists():
            return "go build ./..."
        if (cwd / "Cargo.toml").exists():
            return "cargo build"
    return None


async def _run_project_command(agent, kind: str, extra: str) -> CommandResult:
    s = agent.session
    base = getattr(s.settings.commands, kind) or _detect(s.cwd, kind)
    if not base:
        return CommandResult(
            f'no {kind} command configured; set [commands] {kind} = "..." in .praxis/settings.toml'
        )
    cmd = f"{base} {extra}".strip()
    out = await agent.invoke_tool(
        "bash",
        {
            "command": cmd,
            "timeout_seconds": s.settings.commands.timeout_seconds,
            "description": f"/{kind}",
        },
    )
    status = "FAILED" if out.is_error else "passed"
    if out.is_error:
        s.services["last_failure"] = f"`{cmd}` failed:\n{out.text[-6000:]}"
    return CommandResult(
        f"$ {cmd}\n{out.text[-4000:]}\n[{kind} {status}]"
        + ("  -> /fix to repair" if out.is_error else "")
    )


@command("test", "run the project's tests: /test [extra args]  (commands.test, or auto-detected)")
async def test(agent, args):
    return await _run_project_command(agent, "test", args)


@command("lint", "run the project's linter: /lint [extra args]")
async def lint(agent, args):
    return await _run_project_command(agent, "lint", args)


@command("build", "build the project: /build [extra args]")
async def build(agent, args):
    return await _run_project_command(agent, "build", args)


@command(
    "fix", "fix the last failure (/test, /lint, /build) or a described problem: /fix [details]"
)
async def fix(agent, args):
    template = agent.commands.markdown.get("fix")
    details = args or agent.session.services.get("last_failure")
    if not details:
        return CommandResult(
            "nothing to fix yet: run /test, /lint or /build, or describe the problem"
        )
    return CommandResult(prompt=template.render(details) if template else f"Fix this:\n{details}")


@command("execute", "carry out the approved plan (leaves plan mode)")
async def execute(agent, args):
    s = agent.session
    if s.permissions.mode == "plan":
        s.set_mode(s.settings.permissions.after_plan_mode)
    plan = ""
    if s.scratchpad:
        plans = s.scratchpad.sections().get("Plans", [])
        plan = plans[-1][1] if plans else ""
    prompt = "The plan is approved. Carry it out now, step by step, verifying as you go."
    if plan:
        prompt += f"\n\nThe plan:\n{plan}"
    if args:
        prompt += f"\n\nAlso: {args}"
    return CommandResult(f"mode: {s.permissions.mode}", prompt=prompt)


@command(
    "terminal",
    "run a shell command: /terminal <command>  (alone, in the REPL: toggle terminal mode)",
)
async def terminal(agent, args):
    if not args:
        on = not agent.session.services.get("terminal_mode", False)
        agent.session.services["terminal_mode"] = on
        return CommandResult(
            "terminal mode ON: lines run as shell commands; type `exit` to leave"
            if on
            else "terminal mode OFF"
        )
    out = await agent.invoke_tool("bash", {"command": args, "description": "/terminal"})
    return CommandResult(out.text)


@command("search", "search the codebase: /search <regex> [glob]")
async def search(agent, args):
    pattern, _, glob = args.partition(" ")
    if not pattern:
        return CommandResult("usage: /search <regex> [glob]")
    params = {"pattern": pattern}
    if glob.strip():
        params["glob"] = glob.strip()
    return CommandResult((await agent.invoke_tool("grep", params)).text)


@command("git", "read-only git: /git status | diff | log --oneline -10 | ...")
async def git(agent, args):
    return CommandResult((await agent.invoke_tool("git", {"args": args or "status"})).text)


@command("notebook", "notebooks: /notebook <path> | run <path> [cell ...]")
async def notebook(agent, args):
    verb, _, rest = args.partition(" ")
    if verb == "run" and rest:
        path, *cells = rest.split()
        params = {"path": path}
        if cells:
            params["cells"] = [int(c) for c in cells if c.lstrip("-").isdigit()]
        return CommandResult((await agent.invoke_tool("notebook_run", params)).text)
    if verb:
        return CommandResult(
            (await agent.invoke_tool("notebook_read", {"path": args.strip()})).text
        )
    return CommandResult("usage: /notebook <path> | run <path> [cell ...]")


@command("browser", "browser: /browser <url> | text | screenshot [path] | close")
async def browser(agent, args):
    verb, _, rest = args.partition(" ")
    if not verb:
        return CommandResult("usage: /browser <url> | text | screenshot [path] | close")
    if verb in ("text", "close"):
        out = await agent.invoke_tool("browser", {"action": verb})
    elif verb == "screenshot":
        out = await agent.invoke_tool(
            "browser", {"action": "screenshot", **({"path": rest} if rest else {})}
        )
    else:
        out = await agent.invoke_tool("browser", {"action": "goto", "url": verb})
    return CommandResult(out.text[:4000])


@command("stop", "stop loops (and with `all`, background tasks): /stop [all]")
async def stop(agent, args):
    s = agent.session
    stopped = []
    if s.scheduler:
        for job in [j for j in s.scheduler.list() if j.kind == "interval"]:
            s.scheduler.remove(job.id)
            stopped.append(f"loop {job.id}")
    if args.strip() == "all":
        for task in s.tasks.list():
            if await s.tasks.stop(task.id):
                stopped.append(f"task {task.id}")
    agent.cancel()
    return CommandResult("stopped: " + (", ".join(stopped) if stopped else "nothing was running"))


@command("logs", "recent errors, background task logs and scheduled job history")
async def logs(agent, args):
    s = agent.session
    lines = ["errors (most recent last):"]
    lines += [
        f"  [{e['source']}] {e['message'][:300]}" for e in s.services.get("errors", [])[-15:]
    ] or ["  none"]
    lines.append("background tasks:")
    for task in s.tasks.list():
        tail = s.tasks.tail(task.id, 300).strip().splitlines()[-3:]
        lines.append(f"  {task.id} {task.status} exit={task.exit_code} {task.command[:60]}")
        lines += [f"     | {ln}" for ln in tail]
    history = s.home / "jobs" / "history.jsonl"
    if history.is_file():
        lines.append("scheduled job runs:")
        for raw in history.read_text(encoding="utf-8").splitlines()[-10:]:
            try:
                row = json.loads(raw)
                lines.append(
                    f"  {row['finished_at']} {row['job_id']} {row['status']} "
                    f"attempt={row['attempt']} {row.get('error', '')[:120]}"
                )
            except (ValueError, KeyError):
                continue
    return CommandResult("\n".join(lines))


@command("plugins", "alias of /plugin")
async def plugins_alias(agent, args):
    return await BUILTINS.get("plugin").handler(agent, args)
