"""Tools that reach a person or another agent: ask_user_question and agent (subagents)."""

from __future__ import annotations

import json
from typing import Any

from praxis.runtime.kernel.types import ToolOutput
from praxis.runtime.tools.base import Category, Tool, ToolContext, register_tool

MAX_QUESTIONS = 4
MAX_OPTIONS = 4


def normalise_questions(raw: Any) -> list[dict[str, Any]] | str:
    """Questions in the shape the UI renders, or an error message for the model."""
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_QUESTIONS:
        return f"give 1 to {MAX_QUESTIONS} questions"
    out: list[dict[str, Any]] = []
    for i, q in enumerate(raw):
        if not isinstance(q, dict) or not str(q.get("question", "")).strip():
            return f"question {i + 1} needs a 'question' text"
        options = q.get("options") or []
        if not isinstance(options, list) or not 2 <= len(options) <= MAX_OPTIONS:
            return f"question {i + 1} needs 2 to {MAX_OPTIONS} options"
        clean = []
        for opt in options:
            if isinstance(opt, str):
                opt = {"label": opt}
            if not isinstance(opt, dict) or not str(opt.get("label", "")).strip():
                return f"question {i + 1} has an option without a label"
            clean.append(
                {"label": str(opt["label"])[:80], "description": str(opt.get("description", ""))}
            )
        out.append(
            {
                "question": str(q["question"]),
                "header": str(q.get("header") or f"Q{i + 1}")[:16],
                "multi_select": bool(q.get("multi_select", False)),
                "options": clean,
            }
        )
    return out


@register_tool
class AskUserQuestion(Tool):
    name = "ask_user_question"
    category = Category.META
    description = (
        "Ask the user 1-4 multiple-choice questions when you are blocked on a decision that is "
        "theirs to make. Each question has 2-4 options; the user may also type their own answer. "
        "Returns the chosen answers. Do not use it for things you can find out yourself."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "questions": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "question": {"type": "string"},
                        "header": {"type": "string", "description": "a 1-3 word chip label"},
                        "multi_select": {"type": "boolean"},
                        "options": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "label": {"type": "string"},
                                    "description": {"type": "string"},
                                },
                                "required": ["label"],
                            },
                        },
                    },
                    "required": ["question", "options"],
                },
            }
        },
        "required": ["questions"],
    }

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
        questions = normalise_questions(args.get("questions"))
        if isinstance(questions, str):
            return ToolOutput(questions, is_error=True)
        ask = ctx.services.get("ask_question")
        if ask is None:
            return ToolOutput("nobody can answer questions in this session", is_error=True)
        answered, answers = await ask(questions)
        if not answered:
            return ToolOutput(
                "the user did not answer; proceed with your best judgement and say what you "
                "assumed",
                is_error=True,
            )
        lines = [
            f"{q['question']} -> {answers.get(q['question'], '(no answer)')}" for q in questions
        ]
        return ToolOutput("User answers:\n" + "\n".join(lines), metadata={"answers": answers})


@register_tool
class SpawnAgent(Tool):
    name = "agent"
    category = Category.META
    description = (
        "Start a subagent with a fresh context to research or carry out a self-contained task, "
        "and get its final report back. Give it a complete brief: it sees nothing of this "
        "conversation. read_only (default true) limits it to reading and searching; set false "
        "only when it must edit files, and then it follows this session's permission rules."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "description": {"type": "string", "description": "3-6 words, shown in the agent map"},
            "prompt": {"type": "string", "description": "the full brief"},
            "read_only": {"type": "boolean"},
        },
        "required": ["description", "prompt"],
    }

    def describe(self, args: dict[str, Any]) -> str:
        return f"agent({args.get('description', '')})"

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
        spawn = ctx.services.get("spawn_subagent")
        if spawn is None:
            return ToolOutput("subagents are not available in this session", is_error=True)
        result = await spawn(
            str(args["description"]), str(args["prompt"]), bool(args.get("read_only", True))
        )
        if result.get("error"):
            return ToolOutput(f"subagent failed: {result['error']}", is_error=True, metadata=result)
        return ToolOutput(
            result.get("report") or "(the subagent returned no report)", metadata=result
        )


def answers_from_message(message: str) -> dict[str, str]:
    """The answer endpoint carries answers as a JSON object in `message`."""
    try:
        data = json.loads(message or "{}")
    except ValueError:
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(k): ", ".join(v) if isinstance(v, list) else str(v) for k, v in data.items()}
