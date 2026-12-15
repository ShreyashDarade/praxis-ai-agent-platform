"""Tools that speak to the person directly: messages, files, notifications, goals,
feedback and structured findings. Each emits an event the UI renders on its own card."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from praxis.runtime.kernel.types import ToolOutput
from praxis.runtime.tools.base import Category, Tool, ToolContext, register_tool


def _emit(ctx: ToolContext, kind: str, **data: Any) -> None:
    emit = ctx.services.get("emit")
    if emit is not None:
        emit(kind, **data)


@register_tool
class SendUserMessage(Tool):
    name = "send_user_message"
    category = Category.META
    description = (
        "Send the user a message they should see now, shown apart from your working notes: "
        "a status update during long work, a result, or a heads-up. Markdown allowed."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "message": {"type": "string"},
            "level": {"type": "string", "enum": ["info", "success", "warning"]},
        },
        "required": ["message"],
    }

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
        _emit(ctx, "user_message", message=str(args["message"]), level=args.get("level", "info"))
        return ToolOutput("delivered")


@register_tool
class SendUserFile(Tool):
    name = "send_user_file"
    category = Category.READ
    description = (
        "Hand the user a file from the workspace (a report, an export, an image) as a "
        "download card in their interface."
    )
    input_schema = {
        "type": "object",
        "properties": {"path": {"type": "string"}, "caption": {"type": "string"}},
        "required": ["path"],
    }

    def match_target(self, args: dict[str, Any]) -> str:
        return str(args.get("path", ""))

    def paths(self, args: dict[str, Any]) -> list[str]:
        return [str(args.get("path", ""))]

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
        path = ctx.resolve(str(args["path"]))
        if not path.is_file():
            return ToolOutput(f"no such file: {path}", is_error=True)
        try:
            rel = str(path.relative_to(ctx.cwd)).replace("\\", "/")
        except ValueError:
            rel = str(path)
        _emit(
            ctx,
            "user_file",
            path=rel,
            absolute=str(path),
            size=path.stat().st_size,
            caption=str(args.get("caption", "")),
        )
        return ToolOutput(f"shared {rel} with the user")


@register_tool
class PushNotification(Tool):
    name = "push_notification"
    category = Category.META
    description = (
        "Notify the user outside the conversation (a desktop/browser notification) when "
        "something they are waiting for finishes or needs them. Use sparingly."
    )
    input_schema = {
        "type": "object",
        "properties": {"title": {"type": "string"}, "body": {"type": "string"}},
        "required": ["title"],
    }

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
        title, body = str(args["title"])[:120], str(args.get("body", ""))[:500]
        _emit(ctx, "push_notification", title=title, body=body)
        fire = ctx.services.get("fire_hook")
        if fire:
            fire("notification", {"kind": "push", "message": f"{title}: {body}".strip(": ")})
        inbox: list = ctx.services.setdefault("notifications", [])
        inbox.append({"title": title, "body": body, "at": time.time(), "read": False})
        return ToolOutput("notification sent")


@register_tool
class ReadNotifications(Tool):
    name = "read_notifications"
    category = Category.READ
    description = "Read notifications sent in this session (by you, monitors or scheduled jobs)."
    input_schema = {"type": "object", "properties": {"unread_only": {"type": "boolean"}}}

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
        items = ctx.services.get("notifications") or []
        shown = [n for n in items if not (args.get("unread_only") and n["read"])]
        for n in shown:
            n["read"] = True
        rows = [
            f"{time.strftime('%H:%M', time.localtime(n['at']))} {n['title']}: {n['body']}"
            for n in shown
        ]
        return ToolOutput("\n".join(rows) or "no notifications")


@register_tool
class SetGoal(Tool):
    name = "set_goal"
    category = Category.META
    description = (
        "Record the session's goal in one sentence, with optional success criteria. It is "
        "shown to the user and kept in your context so long work stays on target."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "goal": {"type": "string"},
            "criteria": {"type": "array", "items": {"type": "string"}},
            "status": {"type": "string", "enum": ["active", "achieved", "abandoned"]},
        },
        "required": ["goal"],
    }

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
        goal = {
            "goal": str(args["goal"]),
            "criteria": [str(c) for c in args.get("criteria", [])],
            "status": args.get("status", "active"),
            "set_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        }
        ctx.services["goal"] = goal
        _emit(ctx, "goal_set", **goal)
        return ToolOutput(f"goal recorded ({goal['status']}): {goal['goal']}")


@register_tool
class EndConversation(Tool):
    name = "end_conversation"
    category = Category.META
    description = (
        "End this conversation when the user asks to stop, or when continuing would be "
        "harmful or pointless. Give a short reason; the user can still start a new session."
    )
    input_schema = {
        "type": "object",
        "properties": {"reason": {"type": "string"}},
        "required": ["reason"],
    }

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
        ctx.services["ended"] = {"reason": str(args["reason"]), "at": time.time()}
        _emit(ctx, "conversation_ended", reason=str(args["reason"]))
        return ToolOutput("conversation ended; stop here")


def feedback_file(ctx_or_home) -> Path:
    home = getattr(ctx_or_home, "home", None) or ctx_or_home
    return Path(home) / "feedback.jsonl"


@register_tool
class SendFeedback(Tool):
    name = "send_feedback"
    category = Category.META
    description = (
        "Draft feedback about Praxis itself (a bug, a missing tool, a confusing result). "
        "Drafts are kept locally for the user to review with /feedback; nothing is sent."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "summary": {"type": "string"},
            "details": {"type": "string"},
            "category": {"type": "string", "enum": ["bug", "feature", "quality", "other"]},
        },
        "required": ["summary"],
    }

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
        home = ctx.services.get("runtime_home")
        path = Path(home) / "feedback.jsonl" if home else Path(ctx.scratch_dir) / "feedback.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        row = {
            "summary": str(args["summary"]),
            "details": str(args.get("details", "")),
            "category": args.get("category", "other"),
            "session": ctx.session_id,
            "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "status": "draft",
        }
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row) + "\n")
        return ToolOutput("feedback drafted; the user can review it with /feedback")


@register_tool
class ReportFindings(Tool):
    name = "report_findings"
    category = Category.META
    description = (
        "Report review findings as a typed list (most severe first) so the interface can show "
        "them as cards: file, line, summary, severity (important, nit, pre_existing), category."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "findings": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "file": {"type": "string"},
                        "line": {"type": "integer"},
                        "summary": {"type": "string"},
                        "failure_scenario": {"type": "string"},
                        "severity": {
                            "type": "string",
                            "enum": ["important", "nit", "pre_existing"],
                        },
                        "category": {"type": "string"},
                    },
                    "required": ["file", "summary"],
                },
            }
        },
        "required": ["findings"],
    }

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
        findings = [f for f in args.get("findings", []) if isinstance(f, dict)]
        ctx.services.setdefault("findings", []).extend(findings)
        _emit(ctx, "findings", findings=findings)
        return ToolOutput(f"reported {len(findings)} finding(s)")


@register_tool
class ToolSearch(Tool):
    name = "tool_search"
    category = Category.META
    description = (
        "Some tools are deferred to keep your context small (large MCP servers). Search them "
        "by keyword, or load exact ones with query 'select:name1,name2'. Loaded tools can be "
        "called from your next step."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "query": {"type": "string"},
            "max_results": {"type": "integer", "description": "default 5"},
        },
        "required": ["query"],
    }

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
        catalog = ctx.services.get("deferred_tools")
        if not catalog:
            return ToolOutput("no tools are deferred in this session; every tool is available")
        query = str(args["query"]).strip()
        loaded: set[str] = ctx.services.setdefault("loaded_tools", set())
        if query.startswith("select:"):
            wanted = [n.strip() for n in query[7:].split(",") if n.strip()]
            found = [catalog[n] for n in wanted if n in catalog]
        else:
            words = [w.lower() for w in query.split()]
            scored = []
            for name, tool in catalog.items():
                hay = f"{name} {tool.description}".lower()
                score = sum(hay.count(w) for w in words) + sum(3 for w in words if w in name)
                if score:
                    scored.append((score, name))
            limit = int(args.get("max_results") or 5)
            found = [catalog[n] for _, n in sorted(scored, reverse=True)[:limit]]
        if not found:
            return ToolOutput("no deferred tool matched")
        for tool in found:
            loaded.add(tool.name)
        specs = [tool.spec() for tool in found]
        return ToolOutput(
            "loaded: " + ", ".join(t.name for t in found) + "\n" + json.dumps(specs, indent=1),
            metadata={"loaded": [t.name for t in found]},
        )


@register_tool
class RemoteTrigger(Tool):
    name = "remote_trigger"
    category = Category.EXEC
    description = (
        "Manage triggers on the local Praxis daemon: named prompts that start a background "
        "session when run (by you, a person, or a webhook). action: list | get | create | "
        "update | run."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["list", "get", "create", "update", "run"]},
            "trigger_id": {"type": "string"},
            "name": {"type": "string"},
            "prompt": {"type": "string"},
            "enabled": {"type": "boolean"},
        },
        "required": ["action"],
    }

    def match_target(self, args: dict[str, Any]) -> str:
        return f"{args.get('action')}:{args.get('trigger_id') or args.get('name') or ''}"

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
        import httpx

        from praxis.runtime.tasks.daemon import Daemon

        daemon = Daemon(ctx.settings)
        if not daemon.alive():
            return ToolOutput(
                "the local daemon is not running (start one with `praxis code daemon start`)",
                is_error=True,
            )
        action, tid = args["action"], args.get("trigger_id")
        try:
            with daemon.client() as c:
                if action == "list":
                    r = c.get("/v1/triggers")
                elif action == "get":
                    r = c.get(f"/v1/triggers/{tid}")
                elif action == "create":
                    r = c.post(
                        "/v1/triggers",
                        json={
                            "name": args.get("name") or "trigger",
                            "prompt": args.get("prompt", ""),
                            "cwd": str(ctx.cwd),
                        },
                    )
                elif action == "update":
                    body = {k: args[k] for k in ("name", "prompt", "enabled") if k in args}
                    r = c.patch(f"/v1/triggers/{tid}", json=body)
                else:
                    r = c.post(f"/v1/triggers/{tid}/run")
        except httpx.HTTPError as exc:
            return ToolOutput(f"daemon request failed: {exc}", is_error=True)
        data = r.json()
        data.pop("secret", None) if isinstance(data, dict) else None
        return ToolOutput(json.dumps(data, indent=1), is_error=r.status_code >= 400)


def _artifacts(ctx: ToolContext):
    from praxis.runtime.tasks.artifacts import ArtifactStore

    return ArtifactStore(Path(ctx.services.get("runtime_home") or ctx.scratch_dir))


@register_tool
class ArtifactCreate(Tool):
    name = "artifact_create"
    category = Category.META
    description = (
        "Publish a live HTML page (a report, dashboard, small app) the user can open in the "
        "console. Pages may use `await praxis.db.get(k)` / `praxis.db.set(k, v)` to keep data "
        "between visits. Returns the artifact id; update it with artifact_update."
    )
    input_schema = {
        "type": "object",
        "properties": {"title": {"type": "string"}, "html": {"type": "string"}},
        "required": ["title", "html"],
    }

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
        try:
            meta = _artifacts(ctx).create(str(args["title"]), str(args["html"]), ctx.session_id)
        except ValueError as exc:
            return ToolOutput(str(exc), is_error=True)
        _emit(
            ctx,
            "artifact",
            id=meta["id"],
            title=meta["title"],
            version=1,
            url=f"/a/{meta['id']}/{meta['secret']}/",
        )
        return ToolOutput(
            f"published artifact {meta['id']} ({meta['title']})", metadata={"id": meta["id"]}
        )


@register_tool
class ArtifactUpdate(Tool):
    name = "artifact_update"
    category = Category.META
    description = "Publish a new version of an artifact (the full HTML); earlier versions stay."
    input_schema = {
        "type": "object",
        "properties": {
            "id": {"type": "string"},
            "html": {"type": "string"},
            "note": {"type": "string"},
        },
        "required": ["id", "html"],
    }

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
        try:
            meta = _artifacts(ctx).update(
                str(args["id"]), str(args["html"]), str(args.get("note", ""))
            )
        except (KeyError, OSError):
            return ToolOutput(f"no artifact '{args['id']}'", is_error=True)
        except ValueError as exc:
            return ToolOutput(str(exc), is_error=True)
        n = len(meta["versions"])
        _emit(
            ctx,
            "artifact",
            id=meta["id"],
            title=meta["title"],
            version=n,
            url=f"/a/{meta['id']}/{meta['secret']}/",
        )
        return ToolOutput(f"artifact {meta['id']} is now at version {n}")


@register_tool
class ArtifactList(Tool):
    name = "artifact_list"
    category = Category.READ
    description = "List published artifacts with their versions, and read their comments."
    input_schema = {"type": "object", "properties": {"id": {"type": "string"}}}

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
        store = _artifacts(ctx)
        if args.get("id"):
            try:
                meta = store.get(str(args["id"]))
            except (KeyError, OSError):
                return ToolOutput(f"no artifact '{args['id']}'", is_error=True)
            notes = "\n".join(
                f"- {c['text']}" for c in store.comments(meta["id"]) if not c["resolved"]
            )
            return ToolOutput(
                f"{meta['id']} {meta['title']}: {len(meta['versions'])} version(s)"
                f"\nopen comments:\n{notes or '(none)'}"
            )
        rows = [f"{m['id']}  v{len(m['versions'])}  {m['title']}" for m in store.list()]
        return ToolOutput("\n".join(rows) or "no artifacts")
