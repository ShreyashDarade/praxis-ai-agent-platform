from __future__ import annotations

from praxis.runtime.cli.render import Renderer
from praxis.runtime.cli.terminal import LineInput
from praxis.runtime.permissions import Answer, PermissionRequest, Prompter

_YES, _ALWAYS, _NO = ("y", "yes"), ("a", "always"), ("n", "no")


class TerminalPrompter(Prompter):
    """Asks on the terminal: y (once), a (always this session), n (no, optionally say why).

    An answer that is none of these is asked again rather than read as "no".
    Ctrl+C or end of input counts as "no".
    """

    def __init__(self, line_input: LineInput, renderer: Renderer) -> None:
        self._input = line_input
        self._renderer = renderer

    async def ask(self, request: PermissionRequest) -> Answer:
        if request.kind == "plan":
            self._renderer.line(
                f"\n--- proposed plan ---\n{request.description}\n---------------------", "notice"
            )
            question, valid = "Approve this plan? [y/n] ", _YES + _NO
        else:
            self._renderer.line(f"\n? {request.description}\n  ({request.reason})", "notice")
            question, valid = "Allow? [y]es / [a]lways this session / [n]o: ", _YES + _ALWAYS + _NO
        try:
            while (
                reply := (await self._input.read(question, record=False)).strip().lower()
            ) not in valid:
                self._renderer.line(f"please answer one of: {', '.join(valid)}", "notice")
            if reply in _YES:
                return Answer(True)
            if reply in _ALWAYS:
                return Answer(True, remember=True)
            note = await self._input.read("  reason (optional): ", record=False)
        except (EOFError, KeyboardInterrupt):
            return Answer(False, message="no answer (input closed or interrupted)")
        return Answer(False, message=note.strip())
