"""More session commands: context and workspace, model and output, reviews and agents."""

from __future__ import annotations

import json
import time
from pathlib import Path

from praxis.runtime.agent.commands.router import CommandResult, command
from praxis.runtime.kernel.shell import run_command
from praxis.runtime.kernel.types import Message

OUTPUT_STYLES = {
    "default": "",
    "concise": "Keep replies short: lead with the answer, skip preamble and recaps.",
    "explanatory": "Explain your reasoning and the trade-offs of each change as you work, "
    "with short 'why' notes the user can learn from.",
    "learning": "Teach as you go: explain concepts, and leave small, clearly marked TODO(human) "
    "pieces for the user to write themselves when it helps them learn.",
}


def output_style_text(session) -> str:
    """The active output style's instructions (built-in or .praxis/output-styles/<name>.md)."""
    name = session.settings.ui.output_style
    if name in OUTPUT_STYLES:
        return OUTPUT_STYLES[name]
    for folder in (session.cwd / ".praxis" / "output-styles", Path(session.home) / "output-styles"):
        path = folder / f"{name}.md"
        if path.is_file():
            return path.read_text(encoding="utf-8").strip()
    return ""


def _update(session, section: str, **changes):
    current = getattr(session.settings, section)
    session.settings = session.settings.model_copy(
        update={section: current.model_copy(update=changes)}
    )


async def _side_model(agent, system: str, prompt: str, max_tokens: int = 1200) -> str:
    from praxis.runtime.models.base import ModelRequest

    reply = await agent.side_complete(
        ModelRequest(system=system, messages=[Message.user(prompt)], max_tokens=max_tokens)
    )
    return "".join(b.get("text", "") for b in reply.blocks if b.get("type") == "text").strip()


def _digest(session, limit: int = 40) -> str:
    return "\n".join(
        f"{m.role}: {m.text()[:600]}" for m in session.messages[-limit:] if m.text().strip()
    )


@command("autocompact", "automatic compaction: /autocompact [on|off|<fraction 0.5-0.95>]")
async def autocompact_cmd(agent, args):
    s = agent.session
    value = args.strip().lower()
    if not value:
        frac = s.settings.context.compact_at_fraction
        return CommandResult(f"auto-compaction at {frac:.0%} of the window")
    if value == "off":
        _update(s, "context", compact_at_fraction=1.0)
        return CommandResult("auto-compaction off (only /compact compacts)")
    if value == "on":
        _update(s, "context", compact_at_fraction=0.8)
        return CommandResult("auto-compaction on at 80%")
    try:
        frac = float(value.rstrip("%")) / (100 if value.endswith("%") else 1)
    except ValueError:
        return CommandResult("usage: /autocompact [on|off|0.7|70%]")
    if not 0.3 <= frac <= 1:
        return CommandResult("choose a fraction between 0.3 and 1")
    _update(s, "context", compact_at_fraction=frac)
    return CommandResult(f"auto-compaction at {frac:.0%}")


@command("recap", "summarise the session so far (not added to the conversation)")
async def recap_cmd(agent, args):
    if not agent.session.messages:
        return CommandResult("nothing to recap yet")
    text = await _side_model(
        agent,
        "Summarise this coding session for the user: what was asked, what was done (files, "
        "commands), decisions, and what is left. Short bullet points.",
        _digest(agent.session),
    )
    return CommandResult(text or "(no recap)")


@command("copy", "copy the last (or nth last) agent reply to the clipboard: /copy [n]")
async def copy_cmd(agent, args):
    replies = [m.text() for m in agent.session.messages if m.role == "assistant" and m.text()]
    n = int(args) if args.strip().isdigit() else 1
    if len(replies) < n:
        return CommandResult("no such reply")
    text = replies[-n]
    import subprocess
    import sys

    try:
        if sys.platform == "win32":
            subprocess.run("clip", input=text.encode("utf-16-le"), check=True, shell=True)
        elif sys.platform == "darwin":
            subprocess.run(["pbcopy"], input=text.encode(), check=True)
        else:
            subprocess.run(["xclip", "-selection", "clipboard"], input=text.encode(), check=True)
        return CommandResult(f"copied {len(text)} characters")
    except Exception:  # noqa: BLE001 - no clipboard tool: show the text instead
        return CommandResult(text)


@command("cd", "change the working directory: /cd <path>")
async def cd_cmd(agent, args):
    s = agent.session
    if not args.strip():
        return CommandResult(str(s.cwd))
    target = Path(args.strip()).expanduser()
    target = (target if target.is_absolute() else s.cwd / target).resolve()
    if not target.is_dir():
        return CommandResult(f"not a directory: {target}")
    allowed = [s.original_cwd or s.cwd, *[Path(d) for d in s.settings.permissions.additional_dirs]]
    from praxis.runtime.kernel.fs import is_inside

    if not any(is_inside(target, Path(a).resolve()) for a in allowed):
        return CommandResult("outside the workspace; add it first with /add-dir")
    s.switch_cwd(target)
    return CommandResult(f"working directory: {target}")


@command("add-dir", "let the agent use another folder: /add-dir <path>")
async def add_dir_cmd(agent, args):
    s = agent.session
    if not args.strip():
        dirs = s.settings.permissions.additional_dirs
        return CommandResult("additional directories: " + (", ".join(dirs) or "none"))
    target = Path(args.strip()).expanduser().resolve()
    if not target.is_dir():
        return CommandResult(f"not a directory: {target}")
    dirs = list(dict.fromkeys([*s.settings.permissions.additional_dirs, str(target)]))
    _update(s, "permissions", additional_dirs=dirs)
    s.permissions._extra.append(target)  # noqa: SLF001 - the engine reads it per check
    await s.hooks.run("directory_added", {"path": str(target), "target": str(target)})
    return CommandResult(f"added {target}")


@command("diff", "show uncommitted changes in the workspace (git diff)")
async def diff_cmd(agent, args):
    s = agent.session
    stat = await run_command("git diff --stat HEAD", cwd=s.cwd, timeout=30)
    if stat.exit_code != 0:
        return CommandResult("not a git repository; use /rewind to see file checkpoints")
    full = await run_command(
        f"git diff HEAD {args.strip()}".strip(), cwd=s.cwd, timeout=30, max_chars=20_000
    )
    return CommandResult(
        (stat.output.strip() + "\n\n" + full.output.strip()).strip() or "no changes"
    )


@command("effort", "how hard the model thinks: /effort [low|medium|high|xhigh|max|off]")
async def effort_cmd(agent, args):
    from praxis.runtime.models.factory import create_model

    s = agent.session
    level = args.strip().lower()
    if not level:
        return CommandResult(f"effort: {s.settings.model.effort or 'model default'}")
    if level not in ("low", "medium", "high", "xhigh", "max", "off"):
        return CommandResult("usage: /effort low|medium|high|xhigh|max|off")
    _update(s, "model", effort=None if level == "off" else level)
    if s.settings.model.provider != "scripted":
        agent.model = create_model(s.settings.model)
        agent.compactor._model = agent.model  # noqa: SLF001
    return CommandResult(f"effort: {level}")


@command("fast", "switch to the configured fast model and back (model.fast_model)")
async def fast_cmd(agent, args):
    s = agent.session
    fast = s.settings.model.fast_model
    if not fast:
        return CommandResult("set model.fast_model to use /fast")
    normal = s.services.get("normal_model")
    if normal:
        s.services.pop("normal_model")
        target, label = normal, "normal"
    else:
        s.services["normal_model"] = s.settings.model.name
        target, label = fast, "fast"
    from praxis.runtime.agent.commands.router import BUILTINS

    await BUILTINS.find("model").handler(agent, target)
    return CommandResult(f"{label} mode: {target}")


@command("output-style", "reply style: /output-style [default|concise|explanatory|learning|<name>]")
async def output_style_cmd(agent, args):
    s = agent.session
    name = args.strip()
    if not name:
        custom = sorted(p.stem for p in (s.cwd / ".praxis" / "output-styles").glob("*.md"))
        return CommandResult(
            f"style: {s.settings.ui.output_style}\navailable: "
            + ", ".join([*OUTPUT_STYLES, *custom])
        )
    if (
        name not in OUTPUT_STYLES
        and not (s.cwd / ".praxis" / "output-styles" / f"{name}.md").is_file()
    ):
        return CommandResult(f"unknown style '{name}'")
    _update(s, "ui", output_style=name)
    return CommandResult(f"output style: {name}")


@command("brief", "toggle brief mode: user-facing text only via send_user_message")
async def brief_cmd(agent, args):
    s = agent.session
    _update(s, "ui", brief=not s.settings.ui.brief)
    return CommandResult(f"brief mode {'on' if s.settings.ui.brief else 'off'}")


@command("theme", "terminal and console theme: /theme [auto|dark|light|high-contrast]")
async def theme_cmd(agent, args):
    s = agent.session
    name = args.strip()
    if not name:
        return CommandResult(f"theme: {s.settings.ui.theme}")
    if name not in ("auto", "dark", "light", "high-contrast"):
        return CommandResult("usage: /theme auto|dark|light|high-contrast")
    _update(s, "ui", theme=name)
    s.emit("theme_changed", theme=name)
    return CommandResult(f"theme: {name}")


@command("statusline", "a status line under the prompt: /statusline [<command>|off]")
async def statusline_cmd(agent, args):
    s = agent.session
    value = args.strip()
    if not value:
        cmd = s.settings.ui.status_line
        if not cmd:
            return CommandResult("no status line; /statusline <command> sets one")
        result = await run_command(cmd, cwd=s.cwd, timeout=5)
        return CommandResult(f"{cmd}\n-> {result.output.strip()}")
    _update(s, "ui", status_line=None if value == "off" else value)
    return CommandResult("status line " + ("off" if value == "off" else f"set: {value}"))


@command("keybindings", "show the keybindings file (used by the terminal and the console)")
async def keybindings_cmd(agent, args):
    path = Path(agent.session.home) / "keybindings.json"
    if not path.exists():
        path.write_text(
            json.dumps(
                {
                    "bindings": [
                        {"key": "shift+tab", "command": "cycle-mode", "context": "Chat"},
                        {"key": "escape", "command": "stop", "context": "Chat"},
                        {"key": "ctrl+r", "command": "history-search", "context": "Chat"},
                    ]
                },
                indent=2,
            ),
            encoding="utf-8",
        )
    return CommandResult(f"{path}\n{path.read_text(encoding='utf-8')}")


@command("version", "Praxis runtime version")
async def version_cmd(agent, args):
    from importlib.metadata import PackageNotFoundError, version

    from praxis.runtime.kernel.types import PROTOCOL_VERSION

    try:
        v = version("praxis-platform")
    except PackageNotFoundError:
        v = "source checkout"
    return CommandResult(f"praxis code {v} (protocol {PROTOCOL_VERSION})")


@command("release-notes", "what changed recently")
async def release_notes_cmd(agent, args):
    for candidate in (
        agent.session.cwd / "CHANGELOG.md",
        Path(__file__).resolve().parents[4] / "CHANGELOG.md",
    ):
        if candidate.is_file():
            return CommandResult(candidate.read_text(encoding="utf-8")[:6000])
    return CommandResult("no CHANGELOG.md found")


@command("privacy-settings", "what leaves this machine")
async def privacy_cmd(agent, args):
    s = agent.session
    endpoint = s.settings.model.base_url or "default endpoint"
    return CommandResult(
        "Praxis runs locally. Data leaves this machine only through:\n"
        f"- the model provider ({s.settings.model.provider}, {endpoint})\n"
        "- tools you allow (web_fetch, web_search, MCP servers, bash network access)\n"
        f"- http hooks (allowed URLs: {', '.join(s.settings.hooks.allowed_http_urls) or 'none'})\n"
        "No telemetry is sent. Feedback drafts stay local (/feedback)."
    )


@command("pause-memory", "pause or resume memory files and auto-memory for this session")
async def pause_memory_cmd(agent, args):
    s = agent.session
    paused = not s.services.get("memory_paused", False)
    s.services["memory_paused"] = paused
    _update(s, "memory", include_in_prompt=not paused, auto_update=not paused)
    return CommandResult(f"memory {'paused' if paused else 'resumed'}")


@command("reload-skills", "reload skills from disk")
async def reload_skills_cmd(agent, args):
    s = agent.session
    count = 0
    for source, folder in (
        ("user", Path(s.home) / "skills"),
        ("project", s.cwd / ".praxis" / "skills"),
    ):
        count += s.skills.load_dir(folder, source)
    return CommandResult(f"skills reloaded ({count} found)")


@command("reload-plugins", "reload plugin commands, skills and hooks")
async def reload_plugins_cmd(agent, args):
    s = agent.session
    count = 0
    for folder in s.plugins.skill_dirs():
        count += s.skills.load_dir(folder, "plugin")
    agent.commands.reload() if hasattr(agent.commands, "reload") else None
    return CommandResult(f"plugins reloaded ({count} skill(s))")


@command("skill-doctor", "check every skill for missing descriptions and broken dependencies")
async def skill_doctor_cmd(agent, args):
    s = agent.session
    problems = []
    for sk in s.skills.all(include_disabled=True):
        if not sk.description:
            problems.append(f"{sk.name}: no description (the model cannot tell when to use it)")
        try:
            s.skills.with_dependencies(sk.name)
        except Exception as exc:  # noqa: BLE001
            problems.append(f"{sk.name}: {exc}")
    return CommandResult("\n".join(problems) or f"{len(s.skills.all())} skill(s), no problems")


@command("resume", "list saved sessions to resume (praxis code --resume <id>)")
async def resume_cmd(agent, args):
    from praxis.runtime.agent.commands.sessions import title_of  # noqa: F401

    rows = []
    for d in sorted((Path(agent.session.home) / "sessions").glob("*"), reverse=True)[:20]:
        if not (d / "transcript.jsonl").is_file():
            continue
        try:
            meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            meta = {}
        rows.append(f"{d.name}  {meta.get('title', '')[:50]}  ({meta.get('cwd', '')})")
    return CommandResult("\n".join(rows) or "no saved sessions")


@command("branch", "fork this conversation into a new saved session")
async def branch_cmd(agent, args):
    import shutil

    from praxis.runtime.agent.commands.sessions import set_title, title_of
    from praxis.runtime.agent.session import new_session_id

    s = agent.session
    if not s.transcript_path.is_file():
        return CommandResult("nothing to branch yet")
    new_id = new_session_id()
    target = Path(s.directory).parent / new_id
    target.mkdir(parents=True)
    shutil.copyfile(s.transcript_path, target / "transcript.jsonl")
    (target / "meta.json").write_text(
        json.dumps(
            {
                "cwd": str(s.cwd),
                "title": f"{args.strip() or title_of(s)} (branch)",
                "forked_from": s.id,
                "created": time.strftime("%Y-%m-%dT%H:%M:%S"),
            }
        ),
        encoding="utf-8",
    )
    del set_title
    return CommandResult(f"branched into {new_id}; continue it with: praxis code --resume {new_id}")


@command("fork", "same as /branch")
async def fork_cmd(agent, args):
    from praxis.runtime.agent.commands.router import BUILTINS

    return await BUILTINS.find("branch").handler(agent, args)


@command("session", "this session's id, folder, title and model")
async def session_cmd(agent, args):
    from praxis.runtime.agent.commands.sessions import title_of

    s = agent.session
    return CommandResult(
        f"id: {s.id}\ntitle: {title_of(s)}\nfolder: {s.cwd}\nmodel: "
        f"{s.settings.model.provider}:{s.settings.model.name}\nmode: {s.permissions.mode}\n"
        f"messages: {len(s.messages)}\ntranscript: {s.transcript_path}"
    )


@command("insights", "what happened in this session: tools, errors, tokens, agents")
async def insights_cmd(agent, args):
    s = agent.session
    tools: dict[str, int] = {}
    errors = 0
    for m in s.messages:
        for b in m.content:
            if b.get("type") == "tool_use":
                tools[b["name"]] = tools.get(b["name"], 0) + 1
            if b.get("type") == "tool_result" and b.get("is_error"):
                errors += 1
    top = ", ".join(f"{k} x{v}" for k, v in sorted(tools.items(), key=lambda kv: -kv[1])[:8])
    subs = s.services.get("subagents") or []
    return CommandResult(
        f"tool calls: {sum(tools.values())} ({top or 'none'})\nfailed tool calls: {errors}\n"
        f"tokens: {s.usage.input_tokens:,} in / {s.usage.output_tokens:,} out\n"
        f"subagents: {len(subs)}\nerrors recorded: {len(s.services.get('errors') or [])}"
    )


@command("list-agents", "same as /agents")
async def list_agents_cmd(agent, args):
    from praxis.runtime.agent.commands.router import BUILTINS

    return await BUILTINS.find("agents").handler(agent, args)


@command("bug", "draft a bug report (kept locally, see /feedback)")
async def bug_cmd(agent, args):
    from praxis.runtime.agent.commands.router import BUILTINS

    return await BUILTINS.find("feedback").handler(agent, f"add [bug] {args.strip()}")


@command("subtask", "run a prompt in a subagent: /subtask <prompt>")
async def subtask_cmd(agent, args):
    if not args.strip():
        return CommandResult("usage: /subtask <prompt>")
    result = await agent._spawn_subagent("subtask", args.strip())  # noqa: SLF001
    return CommandResult(result.get("report") or result.get("error") or "(no report)")


REVIEW_SCRIPT = """
async def run(wf, args):
    wf.phase("Review")
    lenses = args["lenses"]
    briefs = [
        f"Review this diff for {lens}. Report only real problems with file:line and a concrete "
        f"failure scenario. Diff:\\n{args['diff']}"
        for lens in lenses
    ]
    reports = await wf.parallel([
        wf.agent(b, label=f"review: {l}", subagent_type="explore") for b, l in zip(briefs, lenses)
    ])
    wf.phase("Verify")
    joined = "\\n\\n".join(f"## {l}\\n{r}" for l, r in zip(lenses, reports))
    return await wf.agent(
        "Adversarially verify these review findings against the code; drop anything you "
        "cannot confirm, then list the confirmed ones most severe first:\\n" + joined,
        label="verify", subagent_type="explore",
    )
"""


@command(
    "ultrareview", "local multi-agent review of uncommitted changes (or a ref): /ultrareview [ref]"
)
async def ultrareview_cmd(agent, args):
    s = agent.session
    ref = args.strip() or "HEAD"
    diff = await run_command(f"git diff {ref}", cwd=s.cwd, timeout=60, max_chars=60_000)
    if diff.exit_code != 0 or not diff.output.strip():
        return CommandResult("nothing to review (no diff against " + ref + ")")
    lenses = ["correctness bugs", "security", "error handling and edge cases", "performance"]
    out = await agent.invoke_tool(
        "workflow",
        {"script": REVIEW_SCRIPT, "args": {"diff": diff.output, "lenses": lenses}},
        approved=True,
    )
    return CommandResult(out.text)


@command("ultraplan", "plan with parallel explorers and an architect: /ultraplan <goal>")
async def ultraplan_cmd(agent, args):
    goal = args.strip()
    if not goal:
        return CommandResult("usage: /ultraplan <goal>")
    script = """
async def run(wf, args):
    wf.phase("Explore")
    notes = await wf.parallel([
        wf.agent(f"For this goal, find {area}. Goal: {args['goal']}", label=area,
                 subagent_type="explore")
        for area in ["the code that must change", "existing patterns and tests to follow",
                     "risks, constraints and dependencies"]
    ])
    wf.phase("Plan")
    return await wf.agent("Write a step-by-step plan for: " + args["goal"] + "\\n\\nFindings:\\n"
                          + "\\n\\n".join(notes), label="architect", subagent_type="plan")
"""
    out = await agent.invoke_tool(
        "workflow", {"script": script, "args": {"goal": goal}}, approved=True
    )
    return CommandResult(out.text)
