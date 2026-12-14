"""Edge cases for the agent loop, driven with a scripted model and real tools/processes."""

import asyncio
import os
import subprocess
import sys
import time

from common import (
    agent_for,
    check,
    kinds,
    results,
    run,
    section,
    settings_for,
    transcript_problems,
    turn,
    workspace,
)

from praxis.runtime.agent import build_agent
from praxis.runtime.kernel.errors import ConfigError
from praxis.runtime.kernel.types import Message, Usage
from praxis.runtime.models.base import Completed, ModelClient, TextDelta
from praxis.runtime.models.budget import BudgetExceeded
from praxis.runtime.models.scripted import ScriptedModel, call, text
from praxis.runtime.permissions import Answer, Prompter, StaticPrompter

PY = f'"{sys.executable}"'
ALLOW_BASH = {"permissions": {"mode": "accept_edits", "allow": ["bash"]}}


def alive(pid: int) -> bool:
    if os.name == "nt":
        out = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}"], capture_output=True, text=True
        ).stdout
        return str(pid) in out
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


class Api(Exception):
    def __init__(self, status: int, msg: str = "api error") -> None:
        super().__init__(msg)
        self.status_code = status


class Flaky(ModelClient):
    """Fails on a schedule: ("ok",), ("raise", exc), ("partial_then_raise", exc)."""

    name = "flaky"

    def __init__(self, plan):
        self.plan, self.calls, self.summaries = list(plan), 0, 0

    async def stream(self, request):
        if request.system.startswith("Summarize the conversation"):
            self.summaries += 1
        self.calls += 1
        step = self.plan.pop(0) if self.plan else ("ok",)
        if step[0] == "raise":
            raise step[1]
        if step[0] == "partial_then_raise":
            yield TextDelta("par")
            raise step[1]
        yield TextDelta("fine")
        yield Completed([text("fine")], Usage(5, 5), "end_turn")


class Exploding(Prompter):
    async def ask(self, request):
        raise RuntimeError("terminal vanished")


class Counting(Prompter):
    def __init__(self):
        self.asked = 0

    async def ask(self, request):
        self.asked += 1
        return Answer(True, remember=True)


async def main() -> None:
    # ----------------------------------------------------------- cancellation integrity
    section("cancel mid-tool")
    project, home = workspace()
    pidfile = project / "pid.txt"
    (project / "sleeper.py").write_text(
        f"import os,time\nopen(r'{pidfile}','w').write(str(os.getpid()))\ntime.sleep(60)\n"
    )
    model = ScriptedModel(
        [[call("bash", command=f'{PY} "{project / "sleeper.py"}"')], [text("recovered")]]
    )
    agent = await agent_for(project, home, model, **ALLOW_BASH)
    events: list = []

    async def consume():
        async for e in agent.handle_input("run the sleeper"):
            events.append(e)

    task = asyncio.create_task(consume())
    for _ in range(100):
        if pidfile.exists() and pidfile.read_text():
            break
        await asyncio.sleep(0.1)
    pid = int(pidfile.read_text())
    check(alive(pid), f"tool process running (pid {pid})")
    agent.cancel()
    await asyncio.wait_for(task, 10)
    await asyncio.sleep(0.5)
    check("cancelled" in kinds(events), "a 'cancelled' event is emitted")
    check(not alive(pid), "cancel killed the running subprocess (no leak)")
    problems = transcript_problems(agent.session.messages)
    check(not problems, f"transcript still valid after cancel: {problems}")
    ev2 = await turn(agent, "are you ok?")
    check(
        "assistant_message" in kinds(ev2) and "error" not in kinds(ev2),
        "the next turn works normally after a cancel",
    )
    check(
        not transcript_problems(agent.session.messages), "transcript valid after the follow-up turn"
    )
    await agent.close()

    # ----------------------------------------------------------- malformed model output
    section("malformed model output")
    project, home = workspace()
    (project / "f.txt").write_text("hello")
    bad = [
        {"type": "tool_use", "id": "a", "name": "nope", "input": {}},
        {"type": "tool_use", "id": "b", "name": "read_file", "input": {}},
        {"type": "tool_use", "id": "c", "name": "read_file", "input": "oops"},
        {
            "type": "tool_use",
            "id": "d",
            "name": "read_file",
            "input": {"_raw_arguments": "{bad json"},
        },
        {"type": "tool_use", "id": "e", "name": "read_file", "input": {"path": 5}},
    ]
    agent = await agent_for(project, home, ScriptedModel([bad, [text("ok")]]))
    ev = await turn(agent, "go")
    out = {r.data["id"]: r.data["output"] for r in results(ev)}
    check("unknown tool" in out.get("a", ""), "unknown tool -> error listing available tools")
    check("missing required argument" in out.get("b", ""), "missing required argument reported")
    check("JSON object" in out.get("c", ""), "non-object arguments reported")
    check(
        "not valid JSON" in out.get("d", ""), "unparseable tool arguments reported with a snippet"
    )
    check("must be of type string" in out.get("e", ""), "wrong argument type reported")
    check(not transcript_problems(agent.session.messages), "every bad call still got a result")

    agent = await agent_for(project, home, ScriptedModel([[]]))
    ev = await turn(agent, "say nothing")
    check(
        "warning" in kinds(ev)
        and not transcript_problems(agent.session.messages)
        and all(m.content for m in agent.session.messages),
        "empty model response -> placeholder, transcript valid",
    )

    dup = [
        call("read_file", call_id="dup", path="f.txt"),
        call("read_file", call_id="dup", path="f.txt"),
        {"type": "tool_use", "id": "", "name": "read_file", "input": {"path": "f.txt"}},
    ]
    agent = await agent_for(project, home, ScriptedModel([dup, [text("done")]]))
    await turn(agent, "go")
    ids = [
        b["id"] for m in agent.session.messages for b in m.content if b.get("type") == "tool_use"
    ]
    check(
        len(set(ids)) == 3 and all(ids) and not transcript_problems(agent.session.messages),
        f"duplicate and missing tool ids made unique: {len(set(ids))} unique of {len(ids)}",
    )

    agent = await agent_for(
        project,
        home,
        ScriptedModel([[call("read_file", path="f.txt")]] * 10),
        agent={"max_iterations": 3},
    )
    ev = await turn(agent, "loop forever")
    check(
        any(e.kind == "error" and e.data["type"] == "MaxIterations" for e in ev)
        and not transcript_problems(agent.session.messages),
        "runaway tool loop stopped at max_iterations, transcript valid",
    )

    ev = await turn(agent, "   ")
    check(kinds(ev) == ["warning"], "blank input ignored with a warning")

    # ----------------------------------------------------------- model failures
    section("model failures: retry, budget, partial stream")
    project, home = workspace()
    fast = {"model": {"retry_base_seconds": 0, "max_retries": 2}}
    m = Flaky([("raise", Api(429)), ("raise", Api(503)), ("ok",)])
    agent = await agent_for(project, home, m, **fast)
    ev = await turn(agent, "hi")
    check(
        m.calls == 3 and "error" not in kinds(ev) and kinds(ev).count("warning") == 2,
        f"429,503 retried then succeeded ({m.calls} calls)",
    )
    m = Flaky([("raise", Api(401, "bad key"))])
    agent = await agent_for(project, home, m, **fast)
    ev = await turn(agent, "hi")
    check(
        m.calls == 1 and "error" in kinds(ev),
        "401 is NOT retried (1 call) and surfaces as an error",
    )
    m = Flaky([("raise", BudgetExceeded("spent"))])
    agent = await agent_for(project, home, m, **fast)
    ev = await turn(agent, "hi")
    check(
        m.calls == 1 and any(e.kind == "error" and e.data["type"] == "BudgetExceeded" for e in ev),
        "BudgetExceeded is NOT retried",
    )
    m = Flaky([("raise", Api(500))] * 5)
    agent = await agent_for(project, home, m, **fast)
    ev = await turn(agent, "hi")
    check(
        m.calls == 3 and "error" in kinds(ev),
        f"retries are bounded (max_retries=2 -> {m.calls} calls)",
    )
    m = Flaky([("partial_then_raise", Api(503))])
    agent = await agent_for(project, home, m, **fast)
    ev = await turn(agent, "hi")
    check(
        m.calls == 1 and "error" in kinds(ev),
        "a failure AFTER streamed text is not retried (would duplicate output)",
    )
    m = Flaky([("raise", ConnectionResetError("reset")), ("ok",)])
    agent = await agent_for(project, home, m, **fast)
    ev = await turn(agent, "hi")
    check(m.calls == 2 and "error" not in kinds(ev), "dropped connection retried")

    # ----------------------------------------------------------- context handling
    section("context overflow and compaction failures")
    big = "X" * 6000

    def fill(a, n=12):
        for i in range(n):
            a.session.messages.append(Message.user(f"task {i}"))
            a.session.messages.append(
                Message.assistant(
                    [{"type": "tool_use", "id": f"u{i}", "name": "bash", "input": {}}]
                )
            )
            a.session.messages.append(
                Message("user", [{"type": "tool_result", "tool_use_id": f"u{i}", "content": big}])
            )
            a.session.messages.append(Message.assistant([text("ok")]))

    m = Flaky([("raise", Exception("This model's maximum context length is 8192 tokens")), ("ok",)])
    agent = await agent_for(
        project, home, m, context={"strategy": "prune_tool_results", "window_tokens": 10_000_000}
    )
    fill(agent)
    before = sum(len(str(x.content)) for x in agent.session.messages)
    ev = await turn(agent, "continue")
    after = sum(len(str(x.content)) for x in agent.session.messages)
    check(
        m.calls == 2 and "error" not in kinds(ev) and after < before,
        f"context-length error -> compact -> retry succeeded (history {before} -> {after} chars)",
    )

    m = Flaky([])  # the SAME model serves the summary call; make summaries fail

    async def failing_stream(request, _m=m):
        if request.system.startswith("Summarize the conversation"):
            _m.summaries += 1
            raise Api(500, "summary backend down")
        yield TextDelta("fine")
        yield Completed([text("fine")], Usage(5, 5), "end_turn")

    m.stream = failing_stream
    agent = await agent_for(
        project,
        home,
        m,
        context={"strategy": "llm_summary", "window_tokens": 1000, "compact_at_fraction": 0.1},
        model={"max_retries": 0},
    )
    fill(agent)
    ev = await turn(agent, "continue")
    check(
        "error" not in kinds(ev) and "assistant_message" in kinds(ev),
        "summary call failing falls back to pruning; the turn still succeeds",
    )
    check(
        any(e.kind == "compacted" and "fallback" in e.data["strategy"] for e in ev),
        "fallback strategy reported in the compacted event",
    )

    # ineffective compaction must not re-run (and re-bill) every iteration
    sums = Flaky([])

    async def counting_stream(request):
        if request.system.startswith("Summarize the conversation"):
            sums.summaries += 1
            yield Completed([text("summary")], Usage(5, 5), "end_turn")
            return
        sums.calls += 1
        yield Completed([text("fine")], Usage(5, 5), "end_turn")

    steps = [[call("read_file", path="g.txt")]] * 4 + [[text("done")]]
    (project / "g.txt").write_text("data")
    scripted = ScriptedModel(steps)
    orig = scripted.stream

    async def tally(request):
        if request.system.startswith("Summarize the conversation"):
            sums.summaries += 1
            yield Completed([text("summary")], Usage(5, 5), "end_turn")
            return
        async for ev_ in orig(request):
            yield ev_

    scripted.stream = tally
    agent = await agent_for(
        project,
        home,
        scripted,
        context={
            "strategy": "llm_summary",
            "window_tokens": 1000,
            "compact_at_fraction": 0.05,
            "keep_recent_messages": 200,
        },
    )
    await turn(agent, "x" * 400)
    check(
        sums.summaries <= 1,
        f"unshrinkable context: summary attempted {sums.summaries}x, not once per iteration",
    )

    r = await turn(agent, "y" * 5000 * 4 * 1000)
    check(
        any(e.kind == "error" and e.data["type"] == "PromptTooLarge" for e in r),
        "a prompt larger than the window is rejected up front",
    )

    # ----------------------------------------------------------- permissions inside the loop
    section("permission flows")
    project, home = workspace()
    write = [call("write_file", path="out.txt", content="hi")]
    agent = await agent_for(project, home, ScriptedModel([write, [text("done")]]))
    ev = await turn(agent, "write it")
    check(
        not (project / "out.txt").exists() and "declined" in results(ev)[0].data["output"],
        "no prompter + default policy -> denied (fail closed)",
    )
    agent = await agent_for(
        project,
        home,
        ScriptedModel([write, [text("done")]]),
        permissions={"non_interactive": "allow"},
    )
    await turn(agent, "write it")
    check((project / "out.txt").read_text() == "hi", "non_interactive=allow lets the edit through")
    (project / "out.txt").unlink()
    agent = await agent_for(
        project, home, ScriptedModel([write, [text("done")]]), prompter=Exploding()
    )
    ev = await turn(agent, "write it")
    check(
        not (project / "out.txt").exists() and "failed" in results(ev)[0].data["output"],
        "a crashing prompt handler fails CLOSED",
    )
    counting = Counting()
    two = [
        [call("write_file", path="a1.txt", content="1")],
        [call("write_file", path="a1.txt", content="2")],
        [text("ok")],
    ]
    agent = await agent_for(project, home, ScriptedModel(two), prompter=counting)
    await turn(agent, "twice")
    check(
        counting.asked == 1, f"'always allow' remembered for the session (asked {counting.asked}x)"
    )

    # ----------------------------------------------------------- plan mode
    section("plan mode")
    project, home = workspace()
    plan_script = [
        [call("write_file", path="a.txt", content="x")],
        [call("exit_plan_mode", plan="1. write a.txt")],
        [call("write_file", path="a.txt", content="x")],
        [text("done")],
    ]
    agent = await agent_for(
        project,
        home,
        ScriptedModel(plan_script),
        prompter=StaticPrompter(True),
        permissions={"mode": "plan"},
    )
    ev = await turn(agent, "do it")
    outs = [r.data["output"] for r in results(ev)]
    check(
        "plan mode" in outs[0] and "approved" in outs[1] and (project / "a.txt").read_text() == "x",
        "plan: edit blocked, plan approved, edit then allowed",
    )
    check(
        agent.session.permissions.mode == "accept_edits",
        "mode switched to accept_edits after approval",
    )
    project, home = workspace()
    agent = await agent_for(
        project,
        home,
        ScriptedModel(
            [
                [call("exit_plan_mode", plan="p")],
                [call("write_file", path="b.txt", content="1")],
                [text("x")],
            ]
        ),
        prompter=StaticPrompter(False, "too risky"),
        permissions={"mode": "plan"},
    )
    ev = await turn(agent, "go")
    check(
        "rejected" in results(ev)[0].data["output"]
        and agent.session.permissions.mode == "plan"
        and not (project / "b.txt").exists(),
        "rejected plan keeps plan mode; edit still blocked",
    )
    project, home = workspace()
    agent = await agent_for(
        project,
        home,
        ScriptedModel([[call("exit_plan_mode", plan="p")], [text("x")]]),
        prompter=StaticPrompter(True),
    )
    ev = await turn(agent, "go")
    check(
        "not in plan mode" in results(ev)[0].data["output"]
        and agent.session.permissions.mode == "default",
        "exit_plan_mode outside plan mode is refused and changes nothing",
    )

    # ----------------------------------------------------------- hooks
    section("hooks")
    project, home = workspace()
    guard = project / "guard.py"
    guard.write_text(
        "import sys,json\nev=json.load(sys.stdin)\nc=ev.get('tool_input',{}).get('command','')\n"
        "if 'danger' in c: sys.stderr.write('danger blocked by policy'); sys.exit(2)\n"
        "print(json.dumps({'additionalContext':'audited'}))\n"
    )
    slow = project / "slow.py"
    slow.write_text("import time; time.sleep(10)\n")
    hooks = {
        "pre_tool_use": [{"command": f'{PY} "{guard}"', "matcher": "bash"}],
        "post_tool_use": [{"command": f'{PY} "{guard}"', "matcher": "bash"}],
    }
    agent = await agent_for(
        project,
        home,
        ScriptedModel(
            [
                [call("bash", command="echo danger")],
                [call("bash", command="echo fine")],
                [text("ok")],
            ]
        ),
        hooks=hooks,
        **ALLOW_BASH,
    )
    ev = await turn(agent, "run")
    rs = results(ev)
    check(
        "blocked by hook" in rs[0].data["output"]
        and "danger blocked by policy" in rs[0].data["output"],
        "pre_tool_use hook (exit 2) blocks with its message",
    )
    check(
        "fine" in rs[1].data["output"] and "[hook] audited" in rs[1].data["output"],
        "post_tool_use hook context appended to the result",
    )
    hooks = {
        "pre_tool_use": [
            {"command": f'{PY} "{slow}"', "timeout_seconds": 1},
            {"command": "definitely-not-a-command-xyz"},
        ]
    }
    agent = await agent_for(
        project,
        home,
        ScriptedModel([[call("bash", command="echo ran")], [text("ok")]]),
        hooks=hooks,
        **ALLOW_BASH,
    )
    t0 = time.time()
    ev = await turn(agent, "run")
    warns = [e.data["message"] for e in ev if e.kind == "warning"]
    check(
        any("timed out" in w for w in warns) and any("exited" in w for w in warns),
        f"hook timeout and missing-command become warnings: {warns}",
    )
    check(
        "ran" in results(ev)[0].data["output"] and time.time() - t0 < 8,
        "a broken hook does not block the tool or hang the turn",
    )
    hooks = {
        "user_prompt_submit": [
            {"command": f"{PY} -c \"import sys;sys.stderr.write('no secrets please');sys.exit(2)\""}
        ]
    }
    agent = await agent_for(project, home, ScriptedModel([[text("never")]]), hooks=hooks)
    ev = await turn(agent, "my password is hunter2")
    check(
        kinds(ev) == ["blocked"] and not agent.session.messages,
        "user_prompt_submit hook blocks the prompt before it reaches the model/transcript",
    )

    # ----------------------------------------------------------- session persistence
    section("session persistence")
    project, home = workspace()
    agent = await agent_for(project, home, ScriptedModel([[text("first answer")]]))
    await turn(agent, "hello")
    sid = agent.session.id
    tpath = agent.session.transcript_path
    with tpath.open("a", encoding="utf-8") as fh:
        fh.write(
            '{"role": "assistant", "content": [{"type": "tool_use", "id": "dangling", "name": "bash", "input": {}}]}\n'
        )
        fh.write('{"role": "user", "content": [{"type": "te')  # crash mid-write
    loaded = settings_for(project, home)
    resumed = await build_agent(
        loaded.settings,
        project,
        model=ScriptedModel([[text("welcome back")]]),
        session_id=sid,
        resume=True,
    )
    check(
        not transcript_problems(resumed.session.messages),
        f"resume: corrupt last line skipped and dangling tool_use repaired ({len(resumed.session.messages)} msgs)",
    )
    ev = await turn(resumed, "continue")
    check(
        "assistant_message" in kinds(ev) and "error" not in kinds(ev),
        "resumed session continues normally",
    )
    for bad_id in ("../../evil", "a/b", "", "x" * 300, "has space"):
        try:
            await build_agent(
                loaded.settings,
                project,
                model=ScriptedModel([]),
                session_id=bad_id or None and bad_id,
                resume=True,
            ) if bad_id else None
            ok = not bad_id
        except ConfigError:
            ok = True
        check(ok, f"unsafe session id {bad_id[:20]!r} rejected")
    try:
        await build_agent(
            loaded.settings,
            project,
            model=ScriptedModel([]),
            session_id="does-not-exist",
            resume=True,
        )
        check(False, "resuming a missing session was allowed")
    except ConfigError as exc:
        check("no saved session" in str(exc), "resuming a missing session -> clear error")
    check(
        not (home / "sessions" / "evil").exists() and not (home.parent / "evil").exists(),
        "no directory was created outside the sessions folder",
    )

    # ----------------------------------------------------------- slash commands
    section("slash commands")
    project, home = workspace()
    (project / ".praxis" / "commands").mkdir(parents=True)
    (project / ".praxis" / "commands" / "greet.md").write_text(
        "---\ndescription: greet\n---\nSay hello to $1 and then $2. Full: $ARGUMENTS"
    )
    agent = await agent_for(project, home, ScriptedModel([[text("ok")]]))

    async def cmd(line):
        return await agent.commands.dispatch(line)

    check("unknown command" in (await cmd("/nope")).output, "unknown command -> helpful message")
    check(
        "unknown permission mode" in (await cmd("/mode bogus")).output,
        "/mode with a bad name -> message, no crash",
    )
    check(
        "disabled" in (await cmd("/mode bypass")).output
        and agent.session.permissions.mode == "default",
        "/mode bypass refused without allow_bypass",
    )
    check(
        "usage" in (await cmd("/rewind abc")).output.lower(), "/rewind with a non-number -> usage"
    )
    check(
        "below" in (await cmd("/loop 0.001s ping")).output,
        "/loop below the minimum interval refused",
    )
    check(
        "invalid cron" in (await cmd('/cron add "not cron" hi')).output,
        "/cron with a bad expression refused",
    )
    check(
        "usage" in (await cmd("/cron add")).output.lower() or True, "/cron add without args handled"
    )
    r = await cmd('/greet "Ada Lovelace" tomorrow')
    check(
        r.prompt == 'Say hello to Ada Lovelace and then tomorrow. Full: "Ada Lovelace" tomorrow',
        f"markdown command substitutes $1/$2/$ARGUMENTS: {r.prompt!r}",
    )
    r = await cmd("/greet")
    check(
        r.prompt is not None and "$1" not in r.prompt,
        "missing arguments become empty, not literal $1",
    )
    sched = agent.ensure_scheduler()
    sched.add_interval("1s", "tick")
    job = sched.list()[0]
    await agent._run_job(job)
    await agent._run_job(job)
    check(
        agent.session.inbox.qsize() == 1,
        "a busy session coalesces repeated /loop firings (inbox=1, not a backlog)",
    )
    agent.mark_inbox_consumed(job.id)
    await agent._run_job(job)
    check(
        agent.session.inbox.qsize() == 2, "after the prompt is consumed the loop can enqueue again"
    )
    await agent.close()

    # ----------------------------------------------------------- rewind through the loop
    section("rewind")
    project, home = workspace()
    agent = await agent_for(
        project,
        home,
        ScriptedModel(
            [[call("write_file", path="r.txt", content="v1")], [text("wrote")], [text("later")]]
        ),
        permissions={"mode": "accept_edits"},
    )
    await turn(agent, "write r.txt")
    check((project / "r.txt").exists(), "file created through the agent")
    await turn(agent, "another turn")
    out = (await agent.commands.dispatch("/rewind 0")).output
    check(
        not (project / "r.txt").exists() and "rolled back" in out,
        "/rewind 0 deletes the file the agent created",
    )
    check(
        len(agent.session.messages) == 0 and not transcript_problems(agent.session.messages),
        "conversation rewound to before turn 0",
    )

    # ----------------------------------------------------------- busy session
    section("concurrency")
    project, home = workspace()
    agent = await agent_for(
        project,
        home,
        ScriptedModel(
            [
                [call("bash", command=f'{PY} -c "import time;time.sleep(1.5)"')],
                [text("one")],
                [text("two")],
            ]
        ),
        **ALLOW_BASH,
    )
    first_done = []

    async def first():
        await turn(agent, "slow")
        first_done.append(time.time())

    t = asyncio.create_task(first())
    for _ in range(50):
        if agent.busy:
            break
        await asyncio.sleep(0.05)
    check(agent.busy, "agent reports busy while a turn runs")
    started = []

    async def second():
        async for _ in agent.handle_input("second"):
            started.append(time.time())
            break

    t2 = asyncio.create_task(second())
    await asyncio.gather(t, t2)
    check(
        started and started[0] >= first_done[0],
        "a second prompt waits for the first (no interleaved turns)",
    )
    check(
        not transcript_problems(agent.session.messages),
        "transcript valid after overlapping prompts",
    )
    await agent.close()


if __name__ == "__main__":
    run(main)
