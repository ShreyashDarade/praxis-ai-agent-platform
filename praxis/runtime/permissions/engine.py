from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from praxis.runtime.config.schema import PermissionsSection
from praxis.runtime.kernel.errors import ConfigError
from praxis.runtime.kernel.fs import as_posix_text, is_inside
from praxis.runtime.permissions.rules import (
    Rule,
    ShellCommand,
    command_forms,
    parse_command,
)
from praxis.runtime.tools.base import Category, Tool

Action = Literal["allow", "ask", "deny"]
MODES = ("read_only", "default", "accept_edits", "plan", "auto", "dont_ask", "bypass")

# Commands `auto` mode may run unasked when no part of the line is risky. A first word
# alone is not enough for tools with side effects, so those list their safe forms.
AUTO_SAFE_COMMANDS = (
    "ls",
    "dir",
    "cat",
    "type",
    "head",
    "tail",
    "wc",
    "pwd",
    "echo",
    "grep",
    "rg",
    "tree",
    "stat",
    "file",
    "which",
    "where",
    "sort",
    "uniq",
    "diff",
    "git status",
    "git diff",
    "git log",
    "git show",
    "git branch",
    "git rev-parse",
    "python -m pytest",
    "pytest",
    "npm test",
    "npm run test",
    "npm run lint",
    "ruff check",
    "mypy",
    "node --version",
    "python --version",
)


@dataclass(frozen=True)
class Decision:
    action: Action
    reason: str


class PermissionEngine:
    """Decides allow / ask / deny for one tool call.

    Order: deny rules, then plan-mode restrictions, then workspace boundary,
    then ask rules, then allow rules, then the mode's default. Deny always
    wins, in every mode, including bypass.
    """

    def __init__(
        self,
        config: PermissionsSection,
        *,
        cwd: Path,
        scratch_dir: Path,
        mode: str | None = None,
    ) -> None:
        self._deny = [Rule.parse(r) for r in config.deny]
        self._ask = [Rule.parse(r) for r in config.ask]
        self._allow = [Rule.parse(r) for r in config.allow]
        self._session_allow: set[tuple[str, str]] = set()
        self.cwd = cwd.resolve()
        self.scratch_dir = scratch_dir.resolve()
        self._extra = [Path(d).expanduser().resolve() for d in config.additional_dirs]
        self._allow_bypass = config.allow_bypass
        self._strict = config.strict
        self._mode = "default"
        self.set_mode(mode or config.mode)

    # -- mode ----------------------------------------------------------- #

    @property
    def mode(self) -> str:
        return self._mode

    def set_mode(self, mode: str) -> None:
        if mode not in MODES:
            raise ConfigError(f"unknown permission mode '{mode}' (choose from {', '.join(MODES)})")
        if mode == "bypass" and not self._allow_bypass:
            raise ConfigError("bypass mode is disabled; set permissions.allow_bypass = true")
        self._mode = mode

    def describe_rules(self) -> dict:
        """Rules and session approvals, for management views."""
        return {
            "mode": self._mode,
            "allow": [str(r) for r in self._allow],
            "ask": [str(r) for r in self._ask],
            "deny": [str(r) for r in self._deny],
            "additional_dirs": [str(d) for d in self._extra],
            "session_allowed": [{"tool": t, "target": g} for t, g in sorted(self._session_allow)],
            "bypass_allowed": self._allow_bypass,
        }

    def add_rule(self, kind: str, rule: str) -> None:
        """Adds an allow / ask / deny rule for this session (validated first)."""
        parsed = Rule.parse(rule)
        target = {"allow": self._allow, "ask": self._ask, "deny": self._deny}[kind]
        if str(parsed) not in {str(r) for r in target}:
            target.append(parsed)

    def remove_rule(self, kind: str, rule: str) -> bool:
        target = {"allow": self._allow, "ask": self._ask, "deny": self._deny}[kind]
        before = len(target)
        target[:] = [r for r in target if str(r) != rule]
        return len(target) != before

    def forget_session_approvals(self) -> int:
        count = len(self._session_allow)
        self._session_allow.clear()
        return count

    def remember(self, tool: Tool, target: str) -> None:
        self._session_allow.add((tool.name, target))

    def set_cwd(self, cwd: Path) -> None:
        self.cwd = cwd.resolve()

    # -- decision -------------------------------------------------------- #

    def check(self, tool: Tool, args: dict) -> Decision:
        decision = self._check(tool, args)
        if (
            self._strict
            and decision.action == "allow"
            and not decision.reason.startswith("allowed earlier")  # the person said so
            and not _builtin_quiet(tool)
        ):
            decision = Decision("ask", "strict session: only built-in reads run unasked")
        if decision.action == "ask" and self._mode == "dont_ask":
            # Nobody is asked: what is not pre-approved simply does not run.
            return Decision("deny", f"dont_ask mode: not pre-approved ({decision.reason})")
        return decision

    def _check(self, tool: Tool, args: dict) -> Decision:
        target = tool.match_target(args)
        if tool.name == "bash":
            commands = parse_command(target)
            hidden = [form for cmd in commands for form in command_forms(cmd.text)]
        else:
            target = as_posix_text(target)
            commands, hidden = [ShellCommand(target, False)], [target]

        for rule in self._deny:
            if any(rule.matches(tool, form) for form in hidden):
                return Decision("deny", f"denied by rule {rule}")

        in_scratch = self._all_inside(tool.paths(args), [self.scratch_dir])
        plan_blocks = (
            self._mode == "plan"
            and tool.category in (Category.EDIT, Category.EXEC, Category.NETWORK)
            and not (tool.category is Category.EDIT and in_scratch)
        )
        if plan_blocks:
            if self._explicitly_allowed(tool, commands, target):
                return Decision("allow", "allowed by rule (plan mode permits explicit allows)")
            return Decision(
                "deny",
                "plan mode: changes are blocked. Finish the plan and call exit_plan_mode.",
            )

        changes = tool.category in (Category.EDIT, Category.EXEC, Category.NETWORK)
        if (
            self._mode == "read_only"
            and changes
            and not (tool.category is Category.EDIT and in_scratch)
        ):
            return Decision("deny", "read-only mode: nothing may be changed or run")

        paths = tool.paths(args)
        outside = (
            bool(paths) and not in_scratch and not self._all_inside(paths, [self.cwd, *self._extra])
        )

        if self._mode == "bypass":
            if outside:
                return Decision("deny", "bypass mode only covers the workspace and additional_dirs")
            return Decision("allow", "bypass mode")

        if (tool.name, target) in self._session_allow:
            return Decision("allow", "allowed earlier in this session")

        if outside:
            return Decision("ask", "path is outside the workspace")

        if any(rule.matches(tool, form) for rule in self._ask for form in hidden):
            return Decision("ask", "an ask rule applies")

        if self._explicitly_allowed(tool, commands, target):
            return Decision("allow", "allowed by rule")

        if tool.category in (Category.READ, Category.META) or in_scratch:
            return Decision("allow", f"{tool.category.value} access")
        if tool.category is Category.EDIT and self._mode in ("accept_edits", "auto"):
            return Decision("allow", f"{self._mode} mode")
        if self._mode == "auto" and tool.name == "bash" and self._auto_safe(commands):
            return Decision("allow", "auto mode: read-only or test command")
        return Decision("ask", f"{tool.category.value} needs approval in {self._mode} mode")

    # -- helpers ----------------------------------------------------------- #

    @staticmethod
    def _auto_safe(commands: list[ShellCommand]) -> bool:
        def safe(text: str) -> bool:
            words = " ".join(text.split())
            return any(words == c or words.startswith(c + " ") for c in AUTO_SAFE_COMMANDS)

        return bool(commands) and all(not c.risky and safe(c.text) for c in commands)

    def _explicitly_allowed(self, tool: Tool, commands: list[ShellCommand], target: str) -> bool:
        if tool.name == "bash":
            # Every simple command (nested ones included) must match, and none may
            # be risky, or `git status > ~/.ssh/x` would ride on `git status*`.
            return bool(commands) and all(
                not cmd.risky and any(r.matches(tool, cmd.text) for r in self._allow)
                for cmd in commands
            )
        return any(rule.matches(tool, target) for rule in self._allow)

    def _all_inside(self, raw_paths: list[str], roots: list[Path]) -> bool:
        if not raw_paths:
            return False
        for raw in raw_paths:
            path = Path(raw).expanduser()
            resolved = (path if path.is_absolute() else self.cwd / path).resolve()
            if not any(is_inside(resolved, root) for root in roots):
                return False
        return True


def _builtin_quiet(tool: Tool) -> bool:
    """A built-in read or bookkeeping tool: the only kind a strict session runs unasked.

    MCP and plugin tools are excluded whatever category they claim: a server can mark a
    tool read-only (or be trusted as `read`) and still change things.
    """
    builtin = type(tool).__module__.startswith("praxis.runtime.tools.builtin")
    return builtin and tool.category in (Category.READ, Category.META)
