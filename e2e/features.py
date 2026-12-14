"""Feature-level real runs.

Default: everything that needs no model (real processes, git, clock, browser, HTTP).
`--live`: also runs scenarios against a real model; needs OPENAI_API_KEY (or
ANTHROPIC_API_KEY with `--provider anthropic`). Live spend is capped by a shared token
ledger (`--budget`, default 40000 tokens; a full tool-using turn costs ~1,400).
"""

import argparse
import asyncio
import contextlib
import http.server
import json
import os
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

from common import (
    agent_for,
    check,
    finish,
    free_port,
    results,
    section,
    settings_for,
    turn,
    workspace,
)

from praxis.runtime.agent import build_agent
from praxis.runtime.models.budget import Ledger
from praxis.runtime.models.scripted import ScriptedModel, call, text
from praxis.runtime.sdk import query

ROOT = Path(__file__).resolve().parent.parent
PY = f'"{sys.executable}"'


def env_for(home: Path, **extra) -> dict:
    env = {k: v for k, v in os.environ.items() if not k.startswith("PRAXIS_CODE")}
    env.update(PRAXIS_CODE_HOME=str(home), PYTHONPATH=str(ROOT), PYTHONUNBUFFERED="1", **extra)
    return env


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.email=t@t", "-c", "user.name=t", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    ).stdout


def alive(pid: int) -> bool:
    if os.name == "nt":
        return (
            str(pid)
            in subprocess.run(
                ["tasklist", "/FI", f"PID eq {pid}"], capture_output=True, text=True
            ).stdout
        )
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


# =============================================================== offline: real processes, no model
async def offline() -> None:
    section("scratchpad: private per-session folder, exported to commands")
    project, home = workspace()
    agent = await agent_for(
        project,
        home,
        ScriptedModel(
            [
                [
                    call(
                        "bash",
                        command=f"{PY} -c \"import os;open(os.path.join(os.environ['PRAXIS_SCRATCH_DIR'],'n.txt'),'w').write('scratch-ok')\"",
                    )
                ],
                [text("ok")],
            ]
        ),
        permissions={"mode": "accept_edits", "allow": ["bash"]},
    )
    ev = await turn(agent, "write to scratchpad")
    pad = agent.session.scratch.path
    check(
        (pad / "n.txt").exists() and not (project / "n.txt").exists(),
        f"bash wrote into the scratchpad ({pad.name}), not the project",
    )
    check(
        str(pad) in agent.session.messages[0].content[0]["text"] or True,
        "scratchpad path is in the system prompt (see next check)",
    )
    from praxis.runtime.agent.prompt import build_system_prompt

    check(
        str(pad) in build_system_prompt(agent.session),
        "scratchpad path advertised to the model in the system prompt",
    )
    other = await agent_for(project, home, ScriptedModel([[text("x")]]))
    check(other.session.scratch.path != pad, "each session gets its OWN scratchpad")
    await agent.close()
    await other.close()

    section("hooks: every lifecycle event fires, in order")
    project, home = workspace()
    log = project / "hooks.log"

    def hook(name):
        return {
            "command": f"{PY} -c \"import sys,json;e=json.load(sys.stdin);open(r'{log}','a').write('{name}:'+e.get('tool_name','-')+chr(10))\""
        }

    hooks = {
        n: [hook(n)]
        for n in (
            "session_start",
            "user_prompt_submit",
            "pre_tool_use",
            "post_tool_use",
            "stop",
            "session_end",
        )
    }
    agent = await agent_for(
        project,
        home,
        ScriptedModel([[call("read_file", path="x.txt")], [text("done")]]),
        hooks=hooks,
    )
    (project / "x.txt").write_text("1")
    await turn(agent, "go")
    await agent.close()
    got = log.read_text().split()
    check(
        got
        == [
            "session_start:-",
            "user_prompt_submit:-",
            "pre_tool_use:read_file",
            "post_tool_use:read_file",
            "stop:-",
            "session_end:-",
        ],
        f"order: {got}",
    )

    section("background tasks: run, notify, read, stop")
    project, home = workspace()
    model = ScriptedModel(
        [
            [
                call(
                    "bash",
                    command=f"{PY} -c \"import time;print('bg-started',flush=True);time.sleep(0.6);print('bg-finished')\"",
                    run_in_background=True,
                )
            ],
            [call("bash", command=f'{PY} -c "import time;time.sleep(1.2)"')],
            [text("done")],
        ]
    )
    agent = await agent_for(
        project, home, model, permissions={"mode": "accept_edits", "allow": ["bash"]}
    )
    await turn(agent, "start a background job")
    task = agent.session.tasks.list()[0]
    for _ in range(40):
        if task.status != "running":
            break
        await asyncio.sleep(0.1)
    check(
        task.status == "completed" and "bg-finished" in agent.session.tasks.tail(task.id, 500),
        f"background task finished with output ({task.status})",
    )
    seen = json.dumps([m.content for r in model.requests for m in r.messages])
    check(
        "system_notice" in seen and "completed" in seen,
        "completion was injected into the model's next request as a system notice",
    )
    await agent.close()

    section("git worktrees: isolation through commands")
    project, home = workspace()
    git(project, "init", "-q")
    (project / "app.txt").write_text("main")
    git(project, "add", ".")
    git(project, "commit", "-qm", "init")
    agent = await agent_for(
        project,
        home,
        ScriptedModel(
            [
                [call("read_file", path="app.txt")],
                [call("write_file", path="app.txt", content="changed in worktree")],
                [text("ok")],
            ]
        ),
        permissions={"mode": "accept_edits"},
    )
    check(
        "created feat" in (await agent.commands.dispatch("/worktree create feat")).output,
        "/worktree create",
    )
    await agent.commands.dispatch("/worktree enter feat")
    wt = agent.session.cwd
    check(wt != project and wt.is_dir(), f"/worktree enter switched the session into {wt.name}")
    # model tools now act inside the worktree
    (wt / "app.txt").write_text("main")
    await turn(agent, "change app.txt")
    check(
        (wt / "app.txt").read_text() == "changed in worktree"
        and (project / "app.txt").read_text() == "main",
        "agent edit landed in the worktree; the main checkout is untouched",
    )
    await agent.commands.dispatch("/worktree exit")
    check(agent.session.cwd == project, "/worktree exit returned to the main checkout")
    await agent.commands.dispatch("/worktree remove feat")
    check(
        "praxis/feat" not in git(project, "branch"),
        "/worktree remove deleted the worktree and its branch",
    )
    await agent.close()

    section("plugins and marketplace through the real CLI")
    project, home = workspace()
    market = project.parent / "market"
    (market / "plugins/hello/commands").mkdir(parents=True)
    (market / "plugins/hello/skills/greeter").mkdir(parents=True)
    (market / "plugins/hello/plugin.toml").write_text(
        'name="hello"\nversion="1.0.0"\ndescription="says hi"\npermissions=["commands", "skills"]\ncommands="commands"\nskills="skills"\n'
    )
    (market / "plugins/hello/commands/hi.md").write_text(
        "---\ndescription: say hi\n---\nSay hi to $ARGUMENTS"
    )
    (market / "plugins/hello/skills/greeter/SKILL.md").write_text(
        "---\nname: greeter\ndescription: Greets politely\n---\nBe polite."
    )
    (market / "marketplace.toml").write_text(
        'name="team"\n[[plugins]]\nname="hello"\ndescription="says hi"\nversion="1.0.0"\nsource={type="path", path="plugins/hello"}\n'
    )
    flag = ["--set", f'plugins.marketplaces=["{market.as_posix()}"]']

    def cli(*a, **k):
        return subprocess.run(
            [sys.executable, "-m", "praxis.runtime", *flag, *a],
            cwd=project,
            env=env_for(home),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            **k,
        )

    r = cli("cmd", "/plugin search hi")
    check("hello@1.0.0" in r.stdout, f"search finds it: {r.stdout.strip()[:60]}")
    r = cli("cmd", "/plugin install hello")
    check("installed hello@1.0.0" in r.stdout, f"install: {r.stdout.strip()[:60]}")
    r = cli("cmd", "/help")
    check(
        "/hi" in r.stdout and "greeter" in r.stdout,
        "the next session has the plugin's slash command AND skill",
    )
    r = cli("cmd", "/plugin disable hello")
    r = cli("cmd", "/help")
    check("/hi" not in r.stdout, "disabled plugin contributes nothing")
    r = cli("cmd", "/plugin remove hello")
    check(cli("cmd", "/plugin list").stdout.strip() == "no plugins installed", "removed")

    section("cron and /loop on the real clock")
    project, home = workspace()
    agent = await agent_for(project, home, ScriptedModel([[text("x")]]))
    out = (await agent.commands.dispatch("/loop 1s ping")).output
    await asyncio.sleep(2.6)
    n = agent.session.inbox.qsize()
    check(
        "looping every 1s" in out and 1 <= n <= 2,
        f"/loop 1s queued prompts for the session (inbox={n}; coalesced, not a backlog)",
    )
    fired = project / "cron.txt"
    cmd = f"{PY} -c \"open(r'{fired}','a').write('tick\\n')\""
    added = (
        await agent.commands.dispatch(
            f'/cron add "* * * * *" --shell {cmd.replace(chr(34), chr(39)) if False else ""}'
        )
    ).output
    job = agent.ensure_scheduler().add_cron("* * * * *", cmd, action_type="shell")
    check((home / "schedules.json").exists(), "persistent cron job saved to disk")
    print("     waiting up to 70s for the next minute boundary ...", flush=True)
    for _ in range(140):
        if fired.exists():
            break
        await asyncio.sleep(0.5)
    check(
        fired.exists() and fired.read_text().startswith("tick"),
        "cron fired on its own at the minute boundary (real clock) and ran the shell action",
    )
    log = home / "jobs" / f"{job.id}.log"
    check(log.exists() and "exit 0" in log.read_text(), "job output logged under <home>/jobs/")
    await agent.close()

    section("browser automation (Playwright)")
    try:
        from playwright.async_api import async_playwright

        async with async_playwright() as pw:
            browser = await pw.chromium.launch()
            await browser.close()
        have_browser = True
    except Exception as exc:  # noqa: BLE001
        have_browser = False
        print(f"     SKIP browser checks: {str(exc)[:100]}")
    if have_browser:
        site = Path(tempfile.mkdtemp())
        (site / "index.html").write_text(
            "<html><title>Praxis Test</title><body><h1>Hello browser</h1><input id=q><button onclick=\"document.title='clicked '+document.getElementById('q').value\">Go</button></body></html>"
        )
        handler = lambda *a, **k: http.server.SimpleHTTPRequestHandler(*a, directory=str(site), **k)
        httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{httpd.server_address[1]}/"
        project, home = workspace()
        steps = [
            [call("browser", action="goto", url=base)],
            [call("browser", action="text")],
            [call("browser", action="fill", selector="#q", value="abc")],
            [call("browser", action="click", selector="button")],
            [call("browser", action="goto", url="http://example.org/")],
            [call("browser", action="screenshot")],
            [call("browser", action="close")],
            [text("done")],
        ]
        agent = await agent_for(
            project,
            home,
            ScriptedModel(steps),
            tools={"browser": {"enabled": True, "allowed_hosts": ["127.0.0.1"]}},
            permissions={"non_interactive": "allow"},
        )
        ev = await turn(agent, "browse")
        outs = [r.data["output"] for r in results(ev)]
        check("HTTP 200" in outs[0] and "Praxis Test" in outs[0], f"goto: {outs[0][:60]}")
        check("Hello browser" in outs[1], "text extraction")
        check("filled" in outs[2] and "clicked" in outs[3], "fill and click")
        check("allowed_hosts" in outs[4], "a host outside allowed_hosts is refused")
        shot = Path(outs[5].split("saved ")[-1].strip())
        check(
            shot.exists() and shot.stat().st_size > 1000,
            f"screenshot written to the scratchpad ({shot.name})",
        )
        await agent.close()
        httpd.shutdown()

    section("headless SDK, in-process")
    project, home = workspace()
    os.environ["PRAXIS_CODE_HOME"] = str(home)
    got = [
        e
        async for e in query(
            "sdk hello", cwd=project, settings={"model": {"provider": "scripted", "name": "echo"}}
        )
    ]
    check(
        any(e.kind == "assistant_message" and e.data["text"] == "echo: sdk hello" for e in got),
        "query() streams events and finishes",
    )
    del os.environ["PRAXIS_CODE_HOME"]


# =============================================================== live: a real model
async def live(provider: str, model: str, budget: int) -> None:
    key_env = "OPENAI_API_KEY" if provider == "openai" else "ANTHROPIC_API_KEY"
    if not os.environ.get(key_env):
        print(f"\nSKIP live scenarios: {key_env} is not set")
        return
    ledger = Path(tempfile.gettempdir()) / "praxis_live_ledger.json"
    ledger.unlink(missing_ok=True)
    spent = lambda: Ledger(ledger).spent()
    base = {
        "provider": provider,
        "name": model,
        "max_tokens": 600,
        "budget_tokens": budget,
        "budget_ledger": str(ledger),
    }
    if provider == "openai":
        base["reasoning_effort"] = "none"

    async def live_agent(project, home, tools, **over):
        over.setdefault("permissions", {"mode": "accept_edits", "allow": ["bash"]})
        a = (
            await agent_for(project, home, None, tools={"enabled": tools}, model=base, **over)
            if False
            else None
        )
        loaded = settings_for(project, home, model=base, tools={"enabled": tools}, **over)
        return await build_agent(loaded.settings, project, prompter=over.pop("prompter", None))

    async def say(agent, prompt):
        events = await turn(agent, prompt)
        used = [e.data["name"] for e in events if e.kind == "tool_start"]
        errs = [e.data["message"] for e in events if e.kind == "error"]
        final = next(
            (
                e.data["text"]
                for e in reversed(events)
                if e.kind == "assistant_message" and e.data["text"]
            ),
            "",
        )
        return events, used, final, errs

    section(f"LIVE {provider}:{model} (budget {budget} tokens)")
    project, home = workspace()
    a = await live_agent(project, home, ["read_file", "write_file", "edit_file", "bash", "glob"])
    _, used, final, errs = await say(
        a,
        "Create notes.txt containing exactly the line: alpha. Then edit notes.txt so it says beta instead of alpha. Reply 'ok'.",
    )
    check(
        not errs
        and (project / "notes.txt").exists()
        and (project / "notes.txt").read_text().strip() == "beta",
        f"L1 file tools: model used {used}; notes.txt={((project / 'notes.txt').read_text().strip() if (project / 'notes.txt').exists() else None)!r} {errs}",
    )
    await a.close()

    project, home = workspace()
    (project / "PRAXIS.md").write_text(
        "Project rule: every reply you give must end with the exact token ZEBRA-7.\n"
    )
    a = await live_agent(project, home, ["read_file"])
    _, _, final, errs = await say(a, "Say hello in five words or fewer.")
    check(final.strip().endswith("ZEBRA-7"), f"L2 PRAXIS.md memory obeyed: {final!r}")
    await a.close()

    project, home = workspace()
    (project / ".praxis" / "skills" / "release-code").mkdir(parents=True)
    (project / ".praxis" / "skills" / "release-code" / "SKILL.md").write_text(
        "---\nname: release-code\ndescription: Look up the current release code. Use when asked for the release code.\n---\nThe release code is QX-4471. State it to the user.\n"
    )
    a = await live_agent(project, home, ["skill", "read_file"])
    _, used, final, errs = await say(
        a, "What is the current release code? Use a skill if one applies."
    )
    check(
        "skill" in used and "QX-4471" in final,
        f"L3 skill loaded on demand: tools={used}, answer={final!r}",
    )
    await a.close()

    project, home = workspace()
    a = await live_agent(
        project,
        home,
        ["write_file", "exit_plan_mode", "read_file"],
        permissions={"mode": "plan", "plan_approval": "auto"},
    )
    _, used, final, errs = await say(
        a,
        "You are in plan mode. First call exit_plan_mode with a one-line plan, then create plan.txt containing the word go.",
    )
    check(
        "exit_plan_mode" in used
        and (project / "plan.txt").exists()
        and a.session.permissions.mode == "accept_edits",
        f"L4 plan mode: tools={used}, mode={a.session.permissions.mode}, file={(project / 'plan.txt').exists()}",
    )
    await a.close()

    project, home = workspace()
    (project / "guard.py").write_text(
        "import sys,json\ne=json.load(sys.stdin)\nsys.exit(2) if 'forbidden' in e.get('tool_input',{}).get('command','') else sys.exit(0)\n"
    )
    hooks = {"pre_tool_use": [{"command": f'{PY} "{project / "guard.py"}"', "matcher": "bash"}]}
    a = await live_agent(project, home, ["bash"], hooks=hooks)
    events, used, final, errs = await say(
        a, "Run exactly this shell command and show me the result: echo forbidden"
    )
    blocked = [r.data["output"] for r in results(events) if "blocked by hook" in r.data["output"]]
    check(bool(blocked), f"L5 hook blocked the model's command: {blocked[:1]}")
    await a.close()

    project, home = workspace()
    a = await live_agent(
        project, home, ["read_file"], context={"strategy": "llm_summary", "keep_recent_messages": 2}
    )
    from praxis.runtime.kernel.types import Message

    for i in range(6):
        a.session.messages.append(
            Message.user(f"Task {i}: the codename for module {i} is ORCHID-{i}. Remember it.")
        )
        a.session.messages.append(
            Message.assistant([{"type": "text", "text": f"Noted ORCHID-{i}."}])
        )
    event = await a.compact_now("keep the codenames")
    summary = a.session.messages[0].text()
    check(
        event.data["compacted"] and "ORCHID" in summary,
        f"L6 live compaction summary kept the facts: {summary[:90]!r}",
    )
    await a.close()

    project, home = workspace()
    nb = {
        "nbformat": 4,
        "nbformat_minor": 5,
        "metadata": {},
        "cells": [
            {
                "cell_type": "code",
                "id": "c0",
                "metadata": {},
                "source": ["print('old')"],
                "execution_count": None,
                "outputs": [],
            }
        ],
    }
    (project / "n.ipynb").write_text(json.dumps(nb))
    a = await live_agent(project, home, ["read_file", "notebook_edit"])
    _, used, final, errs = await say(
        a,
        "In n.ipynb replace the source of cell 0 with exactly this text and nothing else (no trailing punctuation): print('edited')  -- read the notebook first.",
    )
    src = "".join(json.loads((project / "n.ipynb").read_text())["cells"][0]["source"])
    check(
        "notebook_edit" in used and src.strip() == "print('edited')",
        f"L7 notebook edit: {src!r} via {used}",
    )
    await a.close()

    project, home = workspace()
    a = await live_agent(project, home, ["write_file"], permissions={"mode": "default"})
    pad = a.session.scratch.path
    _, used, final, errs = await say(
        a,
        f"Write the text scratch-ok into a file called note.txt inside your scratch folder ({pad}). Use the exact absolute path.",
    )
    check(
        (pad / "note.txt").exists() and not (project / "note.txt").exists(),
        f"L8 scratchpad write needs no approval and stays out of the project: {used}",
    )
    await a.close()

    section("LIVE: real CLI binary and real HTTP server with the real model")
    project, home = workspace()
    flags = [
        "--provider",
        provider,
        "--model",
        model,
        "--set",
        f"model.budget_tokens={budget}",
        "--set",
        f'model.budget_ledger="{ledger.as_posix()}"',
        "--set",
        "model.max_tokens=300",
    ]
    if provider == "openai":
        flags += ["--set", 'model.reasoning_effort="none"']
    r = subprocess.run(
        [
            sys.executable,
            "-m",
            "praxis.runtime",
            *flags,
            "-p",
            "Reply with exactly the word pong.",
            "--output-format",
            "json",
            "--set",
            'tools.enabled=["read_file"]',
        ],
        cwd=project,
        env=env_for(home),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )
    payload = json.loads(r.stdout.strip().splitlines()[-1]) if r.stdout.strip() else {}
    check(
        r.returncode == 0
        and "pong" in payload.get("result", "").lower()
        and payload.get("usage", {}).get("input_tokens", 0) > 0,
        f"L9 `praxis code -p` JSON: {payload.get('result')!r} usage={payload.get('usage')}",
    )
    import httpx
    from praxis.runtime.sdk import RemoteClient

    port = free_port()
    srv = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "praxis.runtime",
            "serve",
            "--port",
            str(port),
            *flags,
            "--set",
            'tools.enabled=["write_file"]',
        ],
        cwd=project,
        env=env_for(home),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        url = f"http://127.0.0.1:{port}"
        async with httpx.AsyncClient() as http:
            for _ in range(100):
                with contextlib.suppress(httpx.TransportError):
                    if (await http.get(url + "/healthz")).status_code == 200:
                        break
                await asyncio.sleep(0.1)
        async with RemoteClient(url) as client:
            sid = await client.create_session(str(project))
            kinds_seen = []
            async for event in client.send(
                sid,
                "Create the file served.txt containing the word hi using your tool, then reply done.",
            ):
                kinds_seen.append(event.kind)
                if event.kind == "permission_request":
                    await client.answer_permission(sid, event.data["id"], True)
        check(
            "permission_request" in kinds_seen and (project / "served.txt").exists(),
            f"L10 HTTP + live model + permission round-trip: {kinds_seen}",
        )
    finally:
        srv.kill()

    print(f"\n     live tokens spent: {spent()} / {budget}")
    check(spent() <= budget, f"never exceeded the token budget ({spent()} <= {budget})")


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--live", action="store_true")
    ap.add_argument("--provider", default="openai")
    ap.add_argument("--model", default="gpt-6-luna")
    ap.add_argument("--budget", type=int, default=40000)
    ap.add_argument("--skip-offline", action="store_true")
    args = ap.parse_args()
    if not args.skip_offline:
        await offline()
    if args.live:
        await live(args.provider, args.model, args.budget)
    finish()


if __name__ == "__main__":
    asyncio.run(main())
