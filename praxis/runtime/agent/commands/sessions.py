"""Session commands: /context, /export, /rename, /btw, /usage, /doctor, /agents.

The helpers here (context_breakdown, export_markdown, set_title, title_of) are
also what the HTTP API serves, so the web UI and the terminal agree.
"""

from __future__ import annotations

import json
import shutil
import sys
import time
from pathlib import Path
from typing import Any

from praxis.runtime.agent.commands.router import CommandResult, command
from praxis.runtime.kernel.types import Message, estimate_tokens, message_tokens

_META = "meta.json"


# -- title ------------------------------------------------------------------ #


def _meta_path(session) -> Path:
    return Path(session.directory) / _META


def read_meta(session) -> dict[str, Any]:
    try:
        return json.loads(_meta_path(session).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def write_meta(session, **changes: Any) -> dict[str, Any]:
    meta = {**read_meta(session), **changes}
    path = _meta_path(session)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(meta, indent=2), encoding="utf-8")
    return meta


def title_of(session) -> str:
    meta = read_meta(session)
    if meta.get("title"):
        return str(meta["title"])
    for m in session.messages:
        if m.role == "user" and m.text().strip():
            first = " ".join(m.text().split())
            return first[:60] + ("…" if len(first) > 60 else "")
    return "New session"


def set_title(session, title: str) -> str:
    title = " ".join(title.split())[:120]
    write_meta(session, title=title)
    return title


# -- context ------------------------------------------------------------------ #


def context_breakdown(agent) -> dict[str, Any]:
    """Where the context window goes: system prompt, memory, tool specs, messages."""
    from praxis.runtime.agent.prompt import build_system_prompt

    s = agent.session
    system = build_system_prompt(s)
    memory_text = getattr(s.memory, "text", "") or ""
    tool_specs = json.dumps([t.spec() for t in s.tools])
    parts = {"user": 0, "assistant": 0, "tool_results": 0, "tool_calls": 0}
    for m in s.messages:
        for block in m.content:
            kind = block.get("type")
            size = estimate_tokens(json.dumps(block) if kind != "text" else block.get("text", ""))
            if kind == "tool_result":
                parts["tool_results"] += size
            elif kind == "tool_use":
                parts["tool_calls"] += size
            elif m.role == "user":
                parts["user"] += size
            else:
                parts["assistant"] += size
    system_tokens = estimate_tokens(system)
    memory_tokens = estimate_tokens(memory_text)
    tools_tokens = estimate_tokens(tool_specs)
    messages_tokens = sum(message_tokens(m) for m in s.messages)
    window = s.settings.context.window_tokens
    used = system_tokens + tools_tokens + messages_tokens
    categories = [
        {"name": "System prompt", "tokens": max(system_tokens - memory_tokens, 0)},
        {"name": "Memory files", "tokens": memory_tokens},
        {"name": "Tool definitions", "tokens": tools_tokens},
        {"name": "Your messages", "tokens": parts["user"]},
        {"name": "Agent replies", "tokens": parts["assistant"]},
        {"name": "Tool calls", "tokens": parts["tool_calls"]},
        {"name": "Tool results", "tokens": parts["tool_results"]},
    ]
    return {
        "window_tokens": window,
        "used_tokens": used,
        "free_tokens": max(window - used, 0),
        "percent": round(100 * used / window, 1) if window else 0,
        "compact_at_percent": round(100 * s.settings.context.compact_at_fraction, 1),
        "messages": len(s.messages),
        "categories": categories,
    }


# -- export -------------------------------------------------------------------- #


def _block_md(block: dict[str, Any]) -> str:
    kind = block.get("type")
    if kind == "text":
        return block.get("text", "")
    if kind == "tool_use":
        args = json.dumps(block.get("input", {}), indent=2)
        return f"**Tool call: `{block.get('name')}`**\n\n```json\n{args}\n```"
    if kind == "tool_result":
        content = block.get("content", "")
        if isinstance(content, list):
            content = "\n".join(c.get("text", "") for c in content if isinstance(c, dict))
        text = str(content)
        if len(text) > 4000:
            text = text[:4000] + "\n[truncated]"
        flag = " (error)" if block.get("is_error") else ""
        return f"<details><summary>Tool result{flag}</summary>\n\n```\n{text}\n```\n</details>"
    return ""


def export_markdown(session) -> str:
    lines = [
        f"# {title_of(session)}",
        "",
        f"- Session: `{session.id}`",
        f"- Folder: `{session.cwd}`",
        f"- Model: {session.settings.model.provider} / {session.settings.model.name}",
        f"- Exported: {time.strftime('%Y-%m-%d %H:%M:%S')}",
        "",
    ]
    for m in session.messages:
        body = "\n\n".join(p for p in (_block_md(b) for b in m.content) if p.strip())
        if not body:
            continue
        who = "User" if m.role == "user" else "Agent"
        if m.role == "user" and all(b.get("type") == "tool_result" for b in m.content):
            who = "Tool"
        lines += [f"## {who}", "", body, ""]
    return "\n".join(lines)


def export_json(session) -> dict[str, Any]:
    return {
        "id": session.id,
        "title": title_of(session),
        "cwd": str(session.cwd),
        "messages": [m.to_api() for m in session.messages],
    }


# -- commands -------------------------------------------------------------------- #


@command("context", "show how the context window is used")
async def context_cmd(agent, args):
    b = context_breakdown(agent)
    lines = [
        f"{b['used_tokens']:,} of {b['window_tokens']:,} tokens ({b['percent']}%), "
        f"{b['free_tokens']:,} free, {b['messages']} messages"
    ]
    for c in b["categories"]:
        share = 100 * c["tokens"] / b["window_tokens"] if b["window_tokens"] else 0
        bar = "#" * max(0, round(share / 2))
        lines.append(f"  {c['name']:<17} {c['tokens']:>8,}  {share:5.1f}%  {bar}")
    return CommandResult("\n".join(lines))


@command("export", "write the conversation to a markdown file: /export [path]")
async def export_cmd(agent, args):
    s = agent.session
    raw = args.strip() or f"praxis-session-{s.id}.md"
    path = Path(raw).expanduser()
    path = path if path.is_absolute() else s.cwd / path
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(export_markdown(s), encoding="utf-8")
    except OSError as exc:
        return CommandResult(f"could not write {path}: {exc}")
    return CommandResult(f"exported {len(s.messages)} messages to {path}")


@command("rename", "name this session: /rename <title>")
async def rename_cmd(agent, args):
    if not args.strip():
        return CommandResult(f"current title: {title_of(agent.session)}\nusage: /rename <title>")
    title = set_title(agent.session, args)
    agent.session.emit("session_renamed", title=title)
    return CommandResult(f"session renamed to: {title}")


@command("btw", "ask a quick side question without adding it to the conversation")
async def btw_cmd(agent, args):
    from praxis.runtime.models.base import ModelRequest

    question = args.strip()
    if not question:
        return CommandResult("usage: /btw <question>")
    s = agent.session
    recent = s.messages[-12:]
    digest = "\n".join(
        f"{m.role}: {m.text()[:800]}" for m in recent if isinstance(m, Message) and m.text().strip()
    )
    reply = await agent.side_complete(
        ModelRequest(
            system=(
                "Answer the user's side question briefly, using the recent conversation as "
                "context. You cannot call tools. Do not continue the main task."
            ),
            messages=[Message.user(f"Recent conversation:\n{digest}\n\nSide question: {question}")],
            max_tokens=800,
        )
    )
    text = "".join(b.get("text", "") for b in reply.blocks if b.get("type") == "text").strip()
    return CommandResult(text or "(no answer)")


@command("usage", "token use and cost: this session, today and the last 7 days")
async def usage_cmd(agent, args):
    s = agent.session
    u = s.usage
    ledger = agent.usage_ledger
    day, week = ledger.totals(86_400), ledger.totals(7 * 86_400)

    def money(v):
        return f" (${v:.4f})" if v is not None else ""

    lines = [
        f"model: {s.settings.model.provider} / {s.settings.model.name}",
        f"this session: {u.input_tokens:,} in / {u.output_tokens:,} out",
        f"today:        {day['tokens']:,} tokens in {day['calls']} calls{money(day['usd'])}",
        f"last 7 days:  {week['tokens']:,} tokens in {week['calls']} calls{money(week['usd'])}",
    ]
    cfg = s.settings.usage
    limits = [
        f"{name} {value}"
        for name, value in (
            ("daily tokens", cfg.daily_token_limit),
            ("weekly tokens", cfg.weekly_token_limit),
            ("daily $", cfg.daily_usd_limit),
            ("weekly $", cfg.weekly_usd_limit),
        )
        if value
    ]
    if limits:
        lines.append("limits: " + ", ".join(limits))
    if s.settings.model.max_budget_usd:
        lines.append(f"session dollar budget: ${s.settings.model.max_budget_usd}")
    subs = s.services.get("subagents") or []
    if subs:
        lines.append(f"subagents run: {len(subs)} (their tokens are included above)")
    return CommandResult("\n".join(lines))


@command("doctor", "check the runtime's setup: python, git, model, folders, optional tools")
async def doctor_cmd(agent, args):
    s = agent.session
    checks: list[tuple[str, bool, str]] = [
        ("python", sys.version_info >= (3, 11), sys.version.split()[0]),
        ("git", shutil.which("git") is not None, shutil.which("git") or "not found"),
        (
            "ripgrep",
            shutil.which("rg") is not None,
            shutil.which("rg") or "not found (grep falls back)",
        ),
        ("node", shutil.which("node") is not None, shutil.which("node") or "not found"),
        ("workspace", s.cwd.is_dir(), str(s.cwd)),
        ("session folder", Path(s.directory).is_dir(), str(s.directory)),
        (
            "model",
            bool(s.settings.model.name),
            f"{s.settings.model.provider} / {s.settings.model.name}",
        ),
    ]
    for module, label in (("trafilatura", "web_fetch extraction"), ("playwright", "browser tool")):
        try:
            __import__(module)
            checks.append((label, True, module))
        except ImportError:
            checks.append((label, False, f"{module} not installed"))
    lines = [f"{'ok ' if ok else '!! '} {name:<22} {detail}" for name, ok, detail in checks]
    return CommandResult("\n".join(lines))


@command("agents", "list the subagents this session has run")
async def agents_cmd(agent, args):
    subs = agent.session.services.get("subagents") or []
    if not subs:
        return CommandResult("no subagents yet; the model starts them with the agent tool")
    lines = [f"{a['id']}  {a['status']:<9} {a['tools']:>3} tools  {a['description']}" for a in subs]
    return CommandResult("\n".join(lines))


@command("goal", "show or set the session goal: /goal [text] | /goal done")
async def goal_cmd(agent, args):
    s = agent.session
    goal = s.services.get("goal")
    text = args.strip()
    if not text:
        if not goal:
            return CommandResult("no goal set; /goal <text> sets one")
        crit = "".join(f"\n  - {c}" for c in goal.get("criteria", []))
        return CommandResult(f"goal ({goal['status']}): {goal['goal']}{crit}")
    if text in ("done", "achieved", "clear", "abandon"):
        if goal:
            goal["status"] = "achieved" if text in ("done", "achieved") else "abandoned"
            s.emit("goal_set", **goal)
        return CommandResult(f"goal marked {goal['status'] if goal else 'cleared'}")
    s.services["goal"] = {
        "goal": text,
        "criteria": [],
        "status": "active",
        "set_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    s.emit("goal_set", **s.services["goal"])
    return CommandResult(f"goal set: {text}")


@command("feedback", "review feedback drafts: /feedback | add <text> | clear")
async def feedback_cmd(agent, args):
    path = Path(agent.session.home) / "feedback.jsonl"
    text = args.strip()
    if text.startswith("add "):
        path.parent.mkdir(parents=True, exist_ok=True)
        row = {
            "summary": text[4:],
            "details": "",
            "category": "other",
            "session": agent.session.id,
            "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "status": "draft",
        }
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row) + "\n")
        return CommandResult("feedback drafted")
    if text == "clear":
        path.unlink(missing_ok=True)
        return CommandResult("feedback drafts cleared")
    try:
        rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]
    except OSError:
        rows = []
    if not rows:
        return CommandResult("no feedback drafts. Drafts stay on this machine; nothing is sent.")
    return CommandResult("\n".join(f"[{r['category']}] {r['at']} {r['summary']}" for r in rows))


@command("findings", "list review findings reported in this session")
async def findings_cmd(agent, args):
    rows = agent.session.services.get("findings") or []
    if not rows:
        return CommandResult("no findings reported")
    return CommandResult(
        "\n".join(
            f"{f.get('severity', '-'):<12} {f['file']}:{f.get('line', '?')}  {f['summary']}"
            for f in rows
        )
    )


@command("workflows", "list workflow files and recent workflow runs")
async def workflows_cmd(agent, args):
    s = agent.session
    files = sorted((s.cwd / ".praxis" / "workflows").glob("*.py"))
    runs_dir = Path(s.directory) / "workflows"
    runs = sorted(runs_dir.glob("wf_*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    lines = ["files: " + (", ".join(f.stem for f in files) or "none (.praxis/workflows/*.py)")]
    for path in runs[:10]:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        state = "failed" if data.get("error") else "ok"
        lines.append(f"{data['run_id']}  {state:<6} {data['agents']} agent(s)  {data['seconds']}s")
    return CommandResult("\n".join(lines))
