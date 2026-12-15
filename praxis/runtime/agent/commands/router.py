"""Slash commands: built-ins, user/project/plugin markdown commands, and skills.

Resolution order: built-in, then markdown commands (project overrides user),
then skills. A markdown command is a prompt template:

    ---
    description: Review the staged changes
    ---
    Review `git diff --staged` and list risks. Focus on: $ARGUMENTS

`$ARGUMENTS` is everything after the command name; `$1`..`$9` are words.
"""

from __future__ import annotations

import shlex
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from praxis.runtime.kernel.registry import Registry
from praxis.runtime.skills import parse_frontmatter

if TYPE_CHECKING:
    from praxis.runtime.agent.loop import Agent


@dataclass
class CommandResult:
    output: str = ""
    prompt: str | None = None  # send this to the model next
    exit: bool = False


Handler = Callable[["Agent", str], Awaitable[CommandResult]]


@dataclass
class Command:
    name: str
    help: str
    handler: Handler


BUILTINS: Registry[Command] = Registry("slash command")


def command(name: str, help_text: str):
    def decorator(fn: Handler) -> Handler:
        BUILTINS.register(name, Command(name, help_text, fn))
        return fn

    return decorator


@dataclass
class MarkdownCommand:
    name: str
    description: str
    body: str
    source: str

    def render(self, args: str) -> str:
        words = shlex.split(args) if args.strip() else []
        text = self.body.replace("$ARGUMENTS", args)
        for index in range(9, 0, -1):
            text = text.replace(f"${index}", words[index - 1] if index <= len(words) else "")
        return text.strip()


def load_markdown_commands(dirs: list[tuple[Path, str]]) -> dict[str, MarkdownCommand]:
    found: dict[str, MarkdownCommand] = {}
    for directory, source in dirs:
        if not directory.is_dir():
            continue
        for path in sorted(directory.rglob("*.md")):
            meta, body = parse_frontmatter(path.read_text(encoding="utf-8", errors="replace"))
            name = path.relative_to(directory).with_suffix("").as_posix().replace("/", ":")
            found[name] = MarkdownCommand(name, str(meta.get("description", "")), body, source)
    return found


class CommandRouter:
    def __init__(self, agent: Agent) -> None:
        # Importing the modules registers their commands.
        from praxis.runtime.agent.commands import (  # noqa: F401
            automation,
            core,
            devops,
            engineering,
            extras,
            integrations,
            plugins,
            sessions,
            workspace,
        )

        self.agent = agent
        s = agent.session
        # Later folders override earlier ones: shipped defaults, plugins, user, project.
        dirs = [(Path(__file__).parent / "templates", "default")]
        dirs += [(d, "plugin") for d in s.plugins.command_dirs()]
        dirs += [(s.home / "commands", "user"), (s.cwd / ".praxis" / "commands", "project")]
        self.markdown = load_markdown_commands(dirs)

    def all_commands(self) -> list[tuple[str, str, str]]:
        rows = [(c.name, c.help, "built-in") for _, c in BUILTINS.items()]
        rows += [(m.name, m.description, m.source) for m in self.markdown.values()]
        rows += [(sk.name, sk.description, "skill") for sk in self.agent.session.skills.all()]
        return sorted(rows)

    async def dispatch(self, line: str) -> CommandResult:
        name, _, args = line[1:].strip().partition(" ")
        args = args.strip()
        builtin = BUILTINS.find(name)
        if builtin:
            return await builtin.handler(self.agent, args)
        custom = self.markdown.get(name)
        if custom:
            return CommandResult(prompt=await self.agent.expand_skill_shell(custom.render(args)))
        skill = self.agent.session.skills.get(name)
        if skill:
            return CommandResult(prompt=await self.agent.expand_skill_shell(skill.render(args)))
        return CommandResult(f"unknown command /{name}. Type /help to list commands.")
