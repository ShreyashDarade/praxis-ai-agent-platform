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
        "Start a subagent with a fresh context and get its report back. Give it a complete "
        "brief: it sees nothing of this conversation. subagent_type picks a kind (explore and "
        "plan are read-only; general-purpose; or a custom type from .praxis/agents). "
        "run_in_background returns at once and the report arrives as a notice; with a `name` "
        "it stays available for send_message. isolation='worktree' gives it its own git "
        "worktree. read_only limits it to reading."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "description": {"type": "string", "description": "3-6 words, shown in the agent map"},
            "prompt": {"type": "string", "description": "the full brief"},
            "subagent_type": {"type": "string"},
            "read_only": {"type": "boolean"},
            "model": {"type": "string", "description": "override the model for this agent"},
            "run_in_background": {"type": "boolean"},
            "name": {"type": "string", "description": "address it later with send_message"},
            "isolation": {"type": "string", "enum": ["worktree"]},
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
            str(args["description"]),
            str(args["prompt"]),
            args.get("read_only"),
            subagent_type=args.get("subagent_type"),
            model=args.get("model"),
            background=bool(args.get("run_in_background")),
            name=args.get("name"),
            isolation=args.get("isolation"),
        )
        if result.get("error"):
            return ToolOutput(
                f"subagent failed: {result['error']}", is_error=True, metadata=_brief(result)
            )
        if result.get("note"):
            return ToolOutput(
                f"subagent {result.get('name') or result['id']} started: {result['note']}",
                metadata=_brief(result),
            )
        return ToolOutput(
            result.get("report") or "(the subagent returned no report)", metadata=_brief(result)
        )


def _brief(record: dict[str, Any]) -> dict[str, Any]:
    return {
        k: record.get(k)
        for k in ("id", "name", "type", "status", "tools", "stats", "worktree", "background")
    }


@register_tool
class SendMessage(Tool):
    name = "send_message"
    category = Category.META
    description = (
        "Send a message to a named background agent or teammate (by name or id); it works on "
        "it next and its reply arrives as a notice. A subagent can message its parent with "
        "to='main'."
    )
    input_schema = {
        "type": "object",
        "properties": {"to": {"type": "string"}, "message": {"type": "string"}},
        "required": ["to", "message"],
    }

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
        to, message = str(args["to"]), str(args["message"])
        if to in ("main", "parent"):
            send = ctx.services.get("send_to_parent")
            if send is None:
                return ToolOutput("this agent has no parent to message", is_error=True)
            send(message)
            return ToolOutput("delivered to the parent agent")
        manager = ctx.services.get("subagent_manager")
        if manager is None:
            return ToolOutput("no agents in this session", is_error=True)
        result = await manager.send(to, message)
        return ToolOutput(result, is_error=result.startswith("no agent") or "cannot" in result)


@register_tool
class ListAgents(Tool):
    name = "list_agents"
    category = Category.READ
    description = "List subagents and teammates in this session with status and tool counts."
    input_schema = {"type": "object", "properties": {}}

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
        rows = []
        for a in ctx.services.get("subagents") or []:
            label = a.get("name") or a["id"]
            team = f" team={a['team']}" if a.get("team") else ""
            rows.append(
                f"{label:<14} {a['status']:<9} {a.get('type', ''):<16} "
                f"{a['tools']:>3} tools{team}  {a['description']}"
            )
        return ToolOutput("\n".join(rows) or "no agents yet")


@register_tool
class TeamCreate(Tool):
    name = "team_create"
    category = Category.META
    description = (
        "Start a team: several named background agents working at once, each with its own "
        "brief. Message them with send_message; stop them all with team_delete."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "team_name": {"type": "string"},
            "members": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "name": {"type": "string"},
                        "prompt": {"type": "string"},
                        "subagent_type": {"type": "string"},
                        "read_only": {"type": "boolean"},
                    },
                    "required": ["name", "prompt"],
                },
            },
        },
        "required": ["team_name", "members"],
    }

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
        manager = ctx.services.get("subagent_manager")
        if manager is None:
            return ToolOutput("teams are not available in this session", is_error=True)
        team = str(args["team_name"])
        started, failed = [], []
        for member in args.get("members", [])[:8]:
            result = await manager.spawn(
                f"{team}: {member['name']}",
                str(member["prompt"]),
                read_only=member.get("read_only"),
                subagent_type=member.get("subagent_type"),
                background=True,
                name=str(member["name"]),
                team=team,
            )
            (failed if result.get("error") else started).append(
                member["name"]
                if not result.get("error")
                else f"{member['name']} ({result['error']})"
            )
        text = f"team {team}: started {', '.join(started) or 'nobody'}"
        if failed:
            text += f"; failed: {', '.join(failed)}"
        return ToolOutput(text, is_error=not started)


@register_tool
class TeamDelete(Tool):
    name = "team_delete"
    category = Category.META
    description = "Stop every agent of a team."
    input_schema = {
        "type": "object",
        "properties": {"team_name": {"type": "string"}},
        "required": ["team_name"],
    }

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
        manager = ctx.services.get("subagent_manager")
        if manager is None:
            return ToolOutput("no teams in this session", is_error=True)
        team = str(args["team_name"])
        members = [a for a in manager.records if a.get("team") == team]
        for a in members:
            await manager.stop(a["id"])
        return ToolOutput(f"stopped {len(members)} agent(s) of team {team}")


def answers_from_message(message: str) -> dict[str, str]:
    """The answer endpoint carries answers as a JSON object in `message`."""
    try:
        data = json.loads(message or "{}")
    except ValueError:
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(k): ", ".join(v) if isinstance(v, list) else str(v) for k, v in data.items()}
