from __future__ import annotations

import json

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
        if request.kind == "question":
            return await self._ask_questions(request)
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

    async def _ask_questions(self, request: PermissionRequest) -> Answer:
        """Numbered choices per question; a number picks an option, other text is the answer."""
        answers: dict[str, str] = {}
        try:
            for q in json.loads(request.description):
                self._renderer.line(f"\n? {q['question']}", "notice")
                for i, opt in enumerate(q["options"], 1):
                    extra = f" - {opt['description']}" if opt.get("description") else ""
                    self._renderer.line(f"  {i}. {opt['label']}{extra}", "notice")
                reply = (
                    await self._input.read("  choose a number or type: ", record=False)
                ).strip()
                picks = [p.strip() for p in reply.split(",") if p.strip()]
                labels = [
                    q["options"][int(p) - 1]["label"]
                    if p.isdigit() and 1 <= int(p) <= len(q["options"])
                    else p
                    for p in picks
                ]
                if labels:
                    answers[q["question"]] = ", ".join(labels)
        except (EOFError, KeyboardInterrupt):
            return Answer(False, message="")
        return Answer(bool(answers), message=json.dumps(answers))

