"""Commands that touch the workspace: memory, hooks, skills, rewind, worktrees."""

from __future__ import annotations

from praxis.runtime.agent.commands.router import CommandResult, command
from praxis.runtime.hooks import EVENTS
from praxis.runtime.memory import append_memory


@command("memory", "PRAXIS.md memory: /memory | add <note> | add --user <note>")
async def memory(agent, args):
    s = agent.session
    if args.startswith("add"):
        note = args[3:].strip()
        user = note.startswith("--user")
        if user:
            note = note[6:].strip()
        if not note:
            return CommandResult("usage: /memory add [--user] <note>")
        target = (s.home / "PRAXIS.md") if user else (s.cwd / "PRAXIS.md")
        append_memory(target, note)
        return CommandResult(f"saved to {target}")
    files = "\n".join(f"  {p}" for p in s.memory.files) or "  (none)"
    return CommandResult(f"memory files loaded:\n{files}\n\n{s.memory.text or '(no memory text)'}")


@command("hooks", "list configured hooks")
async def hooks(agent, args):
    rows = []
    for event in EVENTS:
        for h in agent.session.hooks.commands(event):
            rows.append(f"{event:<20} [{h.matcher}] {h.command}")
    return CommandResult("\n".join(rows) or "no hooks configured")


@command(
    "skills", "skills: /skills | show <name> | enable <name> | disable <name> | versions <name>"
)
async def skills(agent, args):
    index = agent.session.skills
    verb, _, name = args.partition(" ")
    name = name.strip()
    try:
        if verb in ("enable", "disable") and name:
            index.set_enabled(name, verb == "enable")
            return CommandResult(f"{verb}d {name}")
        if verb == "show" and name:
            return CommandResult(
                "\n\n---\n\n".join(s.render() for s in index.with_dependencies(name))
            )
        if verb == "versions" and name:
            skill = next((s for s in index.all(include_disabled=True) if s.name == name), None)
            if skill is None:
                return CommandResult(f"unknown skill '{name}'")
            archive = skill.directory / "versions"
            old = sorted(p.name for p in archive.glob("v*")) if archive.is_dir() else []
            return CommandResult(
                f"{name}: current v{skill.version}; archived: {', '.join(old) or 'none'}"
            )
    except Exception as exc:  # noqa: BLE001 - SkillError
        return CommandResult(f"skills: {exc}")
    rows = []
    for s in index.all(include_disabled=True):
        state = "on " if index.is_enabled(s.name) else "off"
        needs = f"  requires: {', '.join(s.requires)}" if s.requires else ""
        rows.append(f"{s.name:<22} v{s.version:<3} {state}  {s.description}  [{s.source}]{needs}")
    return CommandResult("\n".join(rows) or "no skills found")


@command(
    "rewind",
    "undo edits: /rewind | <turn> [files|chat] [--force] (outside changes kept unless --force)",
)
async def rewind(agent, args):
    s = agent.session
    turns = s.checkpoints.turns()
    if not args:
        if not turns:
            return CommandResult("no file changes recorded yet")
        lines = [f"turn {t['turn']}: {t['label']!r} -> {len(t['files'])} file(s)" for t in turns]
        return CommandResult(
            "\n".join(lines) + "\n\nuse /rewind <turn> to undo that turn and later ones"
        )
    force = "--force" in args.split()
    parts = [p for p in args.split() if p != "--force"]
    try:
        turn = int(parts[0])
    except ValueError:
        return CommandResult("usage: /rewind <turn> [files|chat]")
    scope = parts[1] if len(parts) > 1 else "both"
    out: list[str] = []
    if scope in ("both", "files"):
        restored = s.checkpoints.rewind(turn, force=force)
        rolled = [r for r in restored if r.action != "conflict"]
        out.append(
            f"{len(rolled)} file(s) rolled back: "
            + ", ".join(f"{r.action} {r.path}" for r in rolled)
        )
        kept = [r.path for r in restored if r.action == "conflict"]
        if kept:
            out.append(
                "kept, changed outside the agent since (use --force to overwrite): "
                + ", ".join(kept)
            )
    if scope in ("both", "chat") and turn in s.turn_starts:
        s.replace_messages(s.messages[: s.turn_starts[turn]])
        out.append(f"conversation rewound to before turn {turn}")
    return CommandResult("\n".join(out) or "nothing to rewind")


@command("worktree", "git worktrees: create|list|enter|exit|remove <name> | prune | owners")
async def worktree(agent, args):
    s = agent.session
    if s.worktrees is None:
        return CommandResult("not inside a git repository")
    verb, _, rest = args.partition(" ")
    rest = rest.strip()
    try:
        if verb == "create" and rest:
            info = await s.worktrees.create(rest)
            return CommandResult(
                f"created {info.name} ({info.branch}) at {info.path}\n"
                f"use /worktree enter {info.name} to work in it"
            )
        if verb == "list" or not verb:
            rows = [f"{w.name}\t{w.branch}\t{w.path}" for w in await s.worktrees.list()]
            return CommandResult("\n".join(rows) or "no praxis worktrees")
        if verb == "enter" and rest:
            match = next((w for w in await s.worktrees.list() if w.name == rest), None)
            if match is None:
                return CommandResult(f"no worktree '{rest}'")
            s.switch_cwd(match.path)
            return CommandResult(f"now working in {match.path}")
        if verb == "exit":
            s.switch_cwd(s.original_cwd or s.worktrees.repo_root)
            return CommandResult(f"back in {s.cwd}")
        if verb == "remove" and rest:
            await s.worktrees.remove(rest, force=True)
            return CommandResult(f"removed {rest}")
        if verb == "prune":
            gone = await s.worktrees.prune()
            return CommandResult(f"pruned: {', '.join(gone) or 'nothing'}")
        if verb == "owners":
            rows = [
                f"{n}\t{r['branch']}\tsession {r['owner']}\t{r['created']}"
                for n, r in s.worktrees.associations().items()
            ]
            return CommandResult("\n".join(rows) or "no worktrees recorded")
    except Exception as exc:  # noqa: BLE001
        return CommandResult(f"worktree error: {exc}")
    return CommandResult(
        "usage: /worktree create <name> | list | enter <name> | exit | remove <name>"
    )


@command(
    "scratchpad",
    "persistent notes: /scratchpad | add <section> <text> | done <n> | rm <section> <n> | path",
)
async def scratchpad(agent, args):
    pad = agent.session.scratchpad
    if pad is None:
        return CommandResult("the scratchpad is disabled (scratchpad.enabled = false)")
    verb, _, rest = args.partition(" ")
    rest = rest.strip()
    try:
        if verb in ("", "show"):
            return CommandResult(pad.render())
        if verb == "path":
            return CommandResult(f"{pad.path}  (edit it freely; your prose is preserved)")
        if verb == "add":
            section, _, text = rest.partition(" ")
            matched = next(
                (s for s in pad.sections() if s.lower().startswith(section.lower())), section
            )
            added = pad.add(matched, text)
            return CommandResult("added" if added else "already recorded")
        if verb in ("done", "undone"):
            return CommandResult(f"{verb}: {pad.set_done(int(rest), verb == 'done')}")
        if verb == "rm":
            section, _, number = rest.rpartition(" ")
            return CommandResult(f"removed: {pad.remove(section, int(number))}")
    except (ValueError, Exception) as exc:  # noqa: BLE001
        return CommandResult(f"scratchpad: {exc}")
    return CommandResult(
        "usage: /scratchpad | add <section> <text> | done <n> | rm <section> <n> | path"
    )
