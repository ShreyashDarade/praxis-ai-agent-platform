"""Core commands: help, status, config, model, mode, permissions, compact, clear."""

from __future__ import annotations

import json

from praxis.runtime.agent.commands.router import CommandResult, command
from praxis.runtime.models import create_model
from praxis.runtime.permissions.engine import MODES


@command("help", "list commands")
async def help_(agent, args):
    rows = agent.commands.all_commands()
    width = max((len(n) for n, _, _ in rows), default=4)
    return CommandResult("\n".join(f"/{n:<{width}}  {h}  [{src}]" for n, h, src in rows))


@command("exit", "leave Praxis Code")
async def exit_(agent, args):
    return CommandResult("bye", exit=True)


@command("quit", "leave Praxis Code")
async def quit_(agent, args):
    return CommandResult("bye", exit=True)


@command("clear", "forget the conversation (files and checkpoints stay)")
async def clear(agent, args):
    agent.session.replace_messages([])
    agent.session.last_input_tokens = 0
    return CommandResult("conversation cleared")


@command("status", "session, model, mode and usage")
async def status(agent, args):
    s = agent.session
    jobs = len(s.scheduler.list()) if s.scheduler else 0
    return CommandResult(
        f"session   {s.id}\ncwd       {s.cwd}\n"
        f"model     {s.settings.model.provider}:{s.settings.model.name}\n"
        f"mode      {s.permissions.mode}\nmessages  {len(s.messages)}\n"
        f"tokens    in={s.usage.input_tokens} out={s.usage.output_tokens}\n"
        f"tasks     {sum(t.status == 'running' for t in s.tasks.list())} running\n"
        f"jobs      {jobs} scheduled\nscratch dir {s.scratch.path}"
    )


@command("cost", "token usage this session")
async def cost(agent, args):
    u = agent.session.usage
    return CommandResult(f"input {u.input_tokens} tokens, output {u.output_tokens} tokens")


@command("config", "show effective settings; `/config sources` shows where each value came from")
async def config(agent, args):
    s = agent.session
    if args.strip() == "sources":
        sources = s.services.get("config_sources", {})
        return CommandResult(
            "\n".join(f"{k} <- {v}" for k, v in sorted(sources.items())) or "all defaults"
        )
    return CommandResult(json.dumps(s.settings.model_dump(), indent=2, default=str))


@command("model", "show or change the model: /model [name]")
async def model(agent, args):
    s = agent.session
    if not args:
        return CommandResult(f"{s.settings.model.provider}:{s.settings.model.name}")
    before = s.settings.model.name
    pre = await s.hooks.run("pre_model_switch", {"before": before, "after": args.strip()})
    if pre.blocked:
        return CommandResult(f"model not changed: {pre.reason}")
    updated = s.settings.model.model_copy(update={"name": args.strip()})
    agent.model = create_model(updated)
    agent.compactor._model = agent.model
    s.settings = s.settings.model_copy(update={"model": updated})
    await s.hooks.run("post_model_switch", {"before": before, "after": updated.name})
    return CommandResult(f"model set to {updated.name}")


@command("mode", f"show or set permission mode ({', '.join(MODES)})")
async def mode(agent, args):
    s = agent.session
    if not args:
        return CommandResult(f"mode: {s.permissions.mode}")
    try:
        s.set_mode(args.strip())
    except Exception as exc:  # noqa: BLE001
        return CommandResult(str(exc))
    return CommandResult(f"mode: {s.permissions.mode}")


@command("plan", "enter plan mode (read-only until a plan is approved)")
async def plan(agent, args):
    agent.session.set_mode("plan")
    if args:
        return CommandResult("plan mode on", prompt=args)
    return CommandResult("plan mode on: describe the task and I will plan it first")


@command("permissions", "show the mode and allow/ask/deny rules")
async def permissions(agent, args):
    cfg = agent.session.settings.permissions
    return CommandResult(
        f"mode: {agent.session.permissions.mode}\nallow: {cfg.allow}\nask: {cfg.ask}\n"
        f"deny: {cfg.deny}\nextra dirs: {cfg.additional_dirs}"
    )


@command("tools", "list the tools available to the model")
async def tools(agent, args):
    return CommandResult("\n".join(f"{t.name:<16} {t.category.value}" for t in agent.session.tools))


@command("compact", "summarize old turns to free context: /compact [focus]")
async def compact(agent, args):
    event = await agent.compact_now(args)
    d = event.data
    if not d["compacted"]:
        return CommandResult("nothing to compact yet")
    return CommandResult(f"compacted {d['before']} -> {d['after']} tokens ({d['strategy']})")


@command("init", "have the model write a PRAXIS.md for this project")
async def init(agent, args):
    setup = await agent.session.hooks.run("setup", {"trigger": "init"})
    if setup.blocked:
        return CommandResult(f"setup blocked: {setup.reason}")
    return CommandResult(
        prompt=(
            "Explore this project (README, build files, tests) and write a concise PRAXIS.md at "
            "the "
            "project root with: how to build and test, code conventions, and anything an assistant "
            "must know. Keep it under 60 lines."
        )
    )
