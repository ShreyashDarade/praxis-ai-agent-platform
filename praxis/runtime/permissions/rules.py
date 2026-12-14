"""Permission rules: `tool(pattern)` or a bare `tool`.

`tool` may be a tool name (`bash`, `edit_file`) or a category (`edit`, `read`,
`exec`, `network`), so `edit(src/**)` covers write_file, edit_file and
notebook_edit alike. Patterns are shell-style globs matched against the
tool's target (command, path, URL host).
"""

from __future__ import annotations

import fnmatch
import re
from dataclasses import dataclass

import bashlex

from praxis.runtime.kernel.errors import ConfigError
from praxis.runtime.tools.base import Tool

_RULE = re.compile(r"^\s*([A-Za-z_][\w-]*)\s*(?:\((.*)\))?\s*$", re.DOTALL)


@dataclass(frozen=True)
class Rule:
    tool: str
    pattern: str | None  # None = any target

    @classmethod
    def parse(cls, text: str) -> Rule:
        match = _RULE.match(text)
        if not match:
            raise ConfigError(f"invalid permission rule: {text!r} (expected tool or tool(pattern))")
        return cls(match.group(1), match.group(2))

    def applies_to(self, tool: Tool) -> bool:
        return self.tool in (tool.name, tool.category.value)

    def matches(self, tool: Tool, target: str) -> bool:
        if not self.applies_to(tool):
            return False
        if self.pattern is None:
            return True
        return fnmatch.fnmatchcase(target, self.pattern)

    def __str__(self) -> str:
        return self.tool if self.pattern is None else f"{self.tool}({self.pattern})"


@dataclass(frozen=True)
class ShellCommand:
    """One simple command a shell line would run, as written in the source."""

    text: str
    # True when the command can do more than its words say, or sits where an
    # allow rule cannot reason about it: it has a redirect, contains or sits
    # inside a command/process substitution, or is in a loop, `if` or
    # function body. Risky commands are never auto-allowed.
    risky: bool


# Used only when bashlex cannot parse the line: deny/ask rules still see the
# pieces, and nothing is auto-allowed.
_FALLBACK_SEPARATORS = re.compile(r"\s*(?:&&|\|\||;|\||\n)\s*")
_COMPOUND_KINDS = {"for", "if", "while", "until", "function", "compound"}


def parse_command(command: str) -> list[ShellCommand]:
    """Every simple command in `command`, nested ones included, via bashlex.

    bashlex builds a real bash syntax tree, so quoting is respected
    (`echo "a; rm x"` is one command), and commands hidden in `$(...)`,
    backticks, `<(...)`, loops and `if` bodies are found and checked like
    any other. A line bashlex cannot parse falls back to a plain split with
    every piece marked risky: rules still apply, nothing is auto-allowed.
    """
    text = command.strip()
    if not text:
        return []
    try:
        trees = bashlex.parse(text)
    except Exception:  # noqa: BLE001 - bashlex raises several types for bad input
        return [ShellCommand(part, True) for part in _FALLBACK_SEPARATORS.split(text) if part]
    found: list[ShellCommand] = []
    for tree in trees:
        _collect(tree, text, found, nested=False)
    return found


def _collect(node, source: str, found: list[ShellCommand], *, nested: bool) -> None:
    kind = node.kind
    if kind == "command":
        parts = getattr(node, "parts", [])
        risky = nested or any(part.kind == "redirect" or _has_substitution(part) for part in parts)
        start, end = node.pos
        found.append(ShellCommand(source[start:end].strip(), risky))
        for part in parts:  # commands inside substitutions run too
            for child in _children(part):
                _collect(child, source, found, nested=True)
        return
    inner_nested = nested or kind in _COMPOUND_KINDS
    for child in _children(node):
        _collect(child, source, found, nested=inner_nested)


def _children(node) -> list:
    out: list = []
    for attr in ("parts", "list", "command", "output"):
        value = getattr(node, attr, None)
        if isinstance(value, list):
            out.extend(v for v in value if hasattr(v, "kind"))
        elif hasattr(value, "kind"):
            out.append(value)
    return out


def _has_substitution(node) -> bool:
    if node.kind in ("commandsubstitution", "processsubstitution"):
        return True
    return any(_has_substitution(child) for child in _children(node))


_ENV_ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=\S*\s+")
_WRAPPERS = ("sudo", "nohup", "time", "command", "exec", "env", "nice", "setsid", "stdbuf")


def command_forms(segment: str) -> list[str]:
    """The segment plus every command that could be hiding behind wrappers.

    `FOO=1 rm x`, `sudo rm x` and `sudo -u root nice rm x` all run `rm x`. We
    cannot know which wrapper flags take arguments, so once a wrapper (or env
    assignment) is seen we offer EVERY suffix of the words. Deny and ask rules
    check all of them, so a prefix cannot dodge a rule; this may over-block
    (`sudo echo rm x`) but never under-blocks. Allow rules check only the
    ORIGINAL segment, so a prefix can never sneak a command through one.
    """
    text = segment.strip()
    stripped = text
    while match := _ENV_ASSIGN.match(stripped):
        stripped = stripped[match.end() :]
    words = stripped.split()
    wrapped = stripped != text or (words and words[0] in _WRAPPERS)
    forms = [text]
    if wrapped:
        forms += [" ".join(words[i:]) for i in range(len(words)) if words[i:]]
    return forms
