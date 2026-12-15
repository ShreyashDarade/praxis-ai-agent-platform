from __future__ import annotations

import abc
from dataclasses import dataclass


@dataclass
class PermissionRequest:
    id: str
    tool: str
    target: str
    description: str
    reason: str
    kind: str = "tool"  # tool | plan | question


@dataclass
class Answer:
    allow: bool
    remember: bool = False  # allow the same tool+target for the rest of the session
    message: str = ""
    # For a file edit: the file's content as the person wants it (e.g. only some hunks
    # accepted). The agent writes this instead of its own proposal.
    content: str | None = None


class Prompter(abc.ABC):
    """Whatever can answer 'may I?': a terminal, an HTTP client, an IDE."""

    @abc.abstractmethod
    async def ask(self, request: PermissionRequest) -> Answer: ...


class StaticPrompter(Prompter):
    """Answers every request the same way; used by headless runs and tests."""

    def __init__(self, allow: bool, message: str = "") -> None:
        self._allow = allow
        self._message = message

    async def ask(self, request: PermissionRequest) -> Answer:
        return Answer(self._allow, message=self._message)
