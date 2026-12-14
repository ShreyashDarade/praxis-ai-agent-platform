"""HTTP API.

POST   /v1/sessions                          {cwd?, mode?, resume?} -> {id}
GET    /v1/sessions                          -> {sessions: [...]}
GET    /v1/sessions/{id}                     -> status
POST   /v1/sessions/{id}/messages            {text, stream?} -> SSE events, or JSON
POST   /v1/sessions/{id}/permissions/{rid}   {allow, remember?, message?}
POST   /v1/sessions/{id}/cancel
GET    /v1/sessions/{id}/transcript
GET    /v1/sessions/{id}/tasks
GET    /v1/sessions/{id}/commands            slash commands for autocomplete
GET    /v1/sessions?detail=true              -> {sessions: [{id, title, busy, ...}]}
PATCH  /v1/sessions/{id}                     {title?, mode?}
POST   /v1/sessions/{id}/fork                -> {id} (a copy of the conversation)
GET    /v1/sessions/{id}/export?format=md    markdown or json transcript
GET    /v1/sessions/{id}/context             context window breakdown
GET    /v1/sessions/{id}/checkpoints         turns with file snapshots
POST   /v1/sessions/{id}/rewind              {turn, scope: code|conversation|both, force?}
GET    /v1/sessions/{id}/subagents           subagents started by the agent tool
DELETE /v1/sessions/{id}
GET    /healthz
"""

from __future__ import annotations

import hmac
import json
import os
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from praxis.runtime.agent import structured
from praxis.runtime.agent.commands.sessions import (
    context_breakdown,
    export_json,
    export_markdown,
    read_meta,
    set_title,
    title_of,
    write_meta,
)
from praxis.runtime.config.loader import LoadedSettings
from praxis.runtime.context.compaction import total_tokens
from praxis.runtime.kernel.errors import ConfigError, RuntimeFault
from praxis.runtime.kernel.types import PROTOCOL_VERSION, Event
from praxis.runtime.permissions import Answer
from praxis.runtime.server.manager import (
    DirectoryNotAllowed,
    SessionLimit,
    SessionManager,
    UnknownSession,
)


class NewSession(BaseModel):
    cwd: str | None = None
    mode: str | None = None
    resume: str | None = None
    settings: dict[str, Any] | None = (
        None  # per-session overrides, e.g. {"permissions": {"mode": "read_only"}}
    )


class NewMessage(BaseModel):
    text: str = Field(min_length=1, max_length=500_000)
    stream: bool = True
    background: bool = False  # return 202 + turn_id at once; poll /events and /turns/{id}
    output_schema: dict[str, Any] | None = None  # ask for, parse and check JSON output


class ToolCall(BaseModel):
    args: dict[str, Any] = Field(default_factory=dict)
    approved: bool = False  # the caller approves an `ask` decision (deny rules still apply)


class SkillRun(BaseModel):
    args: str = ""


class FileWrite(BaseModel):
    path: str = Field(min_length=1)
    content: str


class SessionPatch(BaseModel):
    title: str | None = Field(default=None, max_length=200)
    mode: str | None = None


class RewindRequest(BaseModel):
    turn: int = Field(ge=0)
    scope: str = Field(default="both", pattern="^(code|conversation|both)$")
    force: bool = False


class PermissionAnswer(BaseModel):
    allow: bool
    remember: bool = False
    message: str = ""


def create_app(manager: SessionManager, extra_dependencies: list | None = None) -> FastAPI:
    settings = manager.settings.server
    token = os.environ.get(settings.auth_token_env) if settings.auth_token_env else None
    if settings.auth_token_env and not token:
        raise ConfigError(
            f"server.auth_token_env names {settings.auth_token_env}, which is not set"
        )

    async def authenticate(request: Request) -> None:
        if token is None:
            return
        header = request.headers.get("authorization", "")
        supplied = header[7:] if header.lower().startswith("bearer ") else ""
        if not hmac.compare_digest(supplied.encode(), token.encode()):
            raise HTTPException(401, "missing or invalid bearer token")

    app = FastAPI(title="Praxis Code")
    # Everything under /v1 needs the token; a host app (the Praxis API) can add its own auth.
    api = APIRouter(dependencies=[Depends(authenticate), *(extra_dependencies or [])])

    @app.middleware("http")
    async def limit_body(request: Request, call_next):
        length = request.headers.get("content-length")
        if length and length.isdigit() and int(length) > settings.max_body_bytes:
            return JSONResponse({"detail": "request body too large"}, status_code=413)
        return await call_next(request)

    @app.exception_handler(UnknownSession)
    async def _unknown(_: Request, exc: UnknownSession):
        return JSONResponse({"detail": str(exc)}, status_code=404)

    @app.exception_handler(SessionLimit)
    async def _limit(_: Request, exc: SessionLimit):
        return JSONResponse({"detail": str(exc)}, status_code=429)

    @app.exception_handler(DirectoryNotAllowed)
    async def _forbidden(_: Request, exc: DirectoryNotAllowed):
        return JSONResponse({"detail": str(exc)}, status_code=403)

    @app.exception_handler(RuntimeFault)
    async def _fault(_: Request, exc: RuntimeFault):
        return JSONResponse({"detail": str(exc)}, status_code=400)

    @app.get("/healthz")
    async def healthz() -> dict[str, Any]:
        return {"status": "ok", "sessions": len(manager.list())}

    @api.post("/v1/sessions", status_code=201)
    async def create(body: NewSession) -> dict[str, Any]:
        managed = await manager.create(body.cwd, body.mode, body.resume, overrides=body.settings)
        s = managed.agent.session
        return {"id": s.id, "cwd": str(s.cwd), "mode": s.permissions.mode}

    def summary(sid: str) -> dict[str, Any]:
        managed = manager.get(sid)
        agent = managed.agent
        s = agent.session
        return {
            "id": s.id,
            "title": title_of(s),
            "cwd": str(s.cwd),
            "mode": s.permissions.mode,
            "busy": agent._busy.locked(),
            "messages": len(s.messages),
            "pending": len([f for f in managed.prompter.pending.values() if not f.done()]),
            "forked_from": read_meta(s).get("forked_from"),
        }

    @api.get("/v1/sessions")
    async def list_sessions(detail: bool = False) -> dict[str, Any]:
        if detail:
            return {"sessions": [summary(sid) for sid in manager.list()]}
        return {"sessions": manager.list()}

    @api.patch("/v1/sessions/{sid}")
    async def patch_session(sid: str, body: SessionPatch) -> dict[str, Any]:
        agent = manager.get(sid).agent
        s = agent.session
        if body.title is not None:
            if not body.title.strip():
                raise HTTPException(422, "title cannot be empty")
            s.emit("session_renamed", title=set_title(s, body.title))
        if body.mode is not None:
            if agent._busy.locked():
                raise HTTPException(409, "wait for the turn to finish before changing mode")
            try:
                s.set_mode(body.mode)
            except ConfigError as exc:
                raise HTTPException(422, str(exc)) from exc
        return summary(sid)

    @api.post("/v1/sessions/{sid}/fork", status_code=201)
    async def fork(sid: str) -> dict[str, Any]:
        """A new session that starts with a copy of this conversation (files are shared)."""
        import shutil

        from praxis.runtime.agent.session import new_session_id

        source = manager.get(sid).agent.session
        if not source.transcript_path.is_file():
            raise HTTPException(409, "nothing to fork yet: the session has no messages")
        new_id = new_session_id()
        target = Path(source.directory).parent / new_id
        target.mkdir(parents=True, exist_ok=False)
        shutil.copyfile(source.transcript_path, target / "transcript.jsonl")
        managed = await manager.create(str(source.cwd), source.permissions.mode, new_id)
        set_title(managed.agent.session, f"{title_of(source)} (fork)")
        write_meta(managed.agent.session, forked_from=sid)
        return summary(new_id)

    @api.get("/v1/sessions/{sid}/export")
    async def export(sid: str, format: str = "md"):
        from fastapi.responses import PlainTextResponse

        s = manager.get(sid).agent.session
        if format == "json":
            return export_json(s)
        if format != "md":
            raise HTTPException(422, "format must be md or json")
        return PlainTextResponse(
            export_markdown(s),
            media_type="text/markdown; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="praxis-{s.id}.md"'},
        )

    @api.get("/v1/sessions/{sid}/context")
    async def context(sid: str) -> dict[str, Any]:
        return context_breakdown(manager.get(sid).agent)

    @api.get("/v1/sessions/{sid}/checkpoints")
    async def checkpoints(sid: str) -> dict[str, Any]:
        s = manager.get(sid).agent.session
        return {
            "enabled": s.settings.checkpoints.enabled,
            "turns": [
                {**t, "conversation": t["turn"] in s.turn_starts} for t in s.checkpoints.turns()
            ],
        }

    @api.post("/v1/sessions/{sid}/rewind")
    async def rewind(sid: str, body: RewindRequest) -> dict[str, Any]:
        agent = manager.get(sid).agent
        if agent._busy.locked():
            raise HTTPException(409, "the session is running a turn")
        scope = {"code": "files", "conversation": "chat", "both": "both"}[body.scope]
        from praxis.runtime.agent.commands.router import BUILTINS

        result = await BUILTINS.find("rewind").handler(
            agent, f"{body.turn} {scope}" + (" --force" if body.force else "")
        )
        return {"output": result.output, "messages": len(agent.session.messages)}

    @api.get("/v1/sessions/{sid}/config")
    async def session_config(sid: str) -> dict[str, Any]:
        """What governs this session: permissions, hooks, skills, plugins, memory, tools."""
        s = manager.get(sid).agent.session
        return {
            "permissions": s.permissions.describe_rules(),
            "hooks": s.hooks.configured(),
            "skills": [
                {"name": k.name, "description": k.description, "source": k.source}
                for k in s.skills.all()
            ],
            "plugins": [
                {
                    "name": p.name,
                    "version": p.version,
                    "description": p.description,
                    "enabled": p.enabled,
                }
                for p in s.plugins.installed()
            ],
            "memory": {"files": [str(f) for f in s.memory.files], "chars": len(s.memory.text)},
            "tools": [{"name": t.name, "category": t.category.value} for t in s.tools],
            "model": {"provider": s.settings.model.provider, "name": s.settings.model.name},
        }

    @api.delete("/v1/sessions/{sid}/approvals")
    async def forget_approvals(sid: str) -> dict[str, Any]:
        """Forget the "always allow" answers given in this session."""
        return {"forgotten": manager.get(sid).agent.session.permissions.forget_session_approvals()}

    @api.get("/v1/sessions/{sid}/subagents")
    async def subagents(sid: str) -> dict[str, Any]:
        return {"subagents": manager.get(sid).agent.session.services.get("subagents") or []}

    @api.get("/v1/sessions/{sid}")
    async def status(sid: str) -> dict[str, Any]:
        agent = manager.get(sid).agent
        s = agent.session
        return {
            "id": s.id,
            "cwd": str(s.cwd),
            "mode": s.permissions.mode,
            "busy": agent._busy.locked(),
            "messages": len(s.messages),
            "usage": {"input_tokens": s.usage.input_tokens, "output_tokens": s.usage.output_tokens},
            "model": {"provider": s.settings.model.provider, "name": s.settings.model.name},
            "context": {
                "used_tokens": total_tokens(s.messages),
                "window_tokens": s.settings.context.window_tokens,
            },
            "todos": s.services.get("todos") or [],
            "title": title_of(s),
            "subagents": len(s.services.get("subagents") or []),
        }

    @api.get("/v1/sessions/{sid}/commands")
    async def commands(sid: str) -> dict[str, Any]:
        """Slash commands this session accepts (built-ins, markdown commands, skills)."""
        agent = manager.get(sid).agent
        return {
            "commands": [
                {"name": name, "help": help_text, "source": source}
                for name, help_text, source in agent.commands.all_commands()
            ]
        }

    @api.post("/v1/sessions/{sid}/messages")
    async def message(sid: str, body: NewMessage, request: Request):
        agent = manager.get(sid).agent
        if agent._busy.locked():
            raise HTTPException(409, "the session is already running a turn")

        managed = manager.get(sid)
        text = body.text + (
            structured.instruction(body.output_schema) if body.output_schema else ""
        )
        if body.background:
            return JSONResponse({"turn_id": managed.start_background(text)}, status_code=202)

        async def events() -> AsyncIterator[dict[str, Any]]:
            final = ""
            async for event in agent.handle_input(text):
                if event.kind == "assistant_message" and event.data.get("text"):
                    final = event.data["text"]
                yield event.to_dict()
            if body.output_schema:
                value, problem = structured.parse(final, body.output_schema)
                yield Event("structured", {"value": value, "error": problem}).to_dict()

        if not body.stream:
            collected, final, result = [], "", None
            async for event in events():
                collected.append(event)
                if event["kind"] == "assistant_message" and event["data"].get("text"):
                    final = event["data"]["text"]
                if event["kind"] == "structured":
                    result = event["data"]
            return {"text": final, "events": collected, "structured": result, "v": PROTOCOL_VERSION}

        async def sse() -> AsyncIterator[str]:
            stream = events()
            try:
                async for event in stream:
                    yield f"data: {json.dumps(event, default=str)}\n\n"
                    if await request.is_disconnected():
                        break
            finally:
                # A client that went away must not leave a turn running (and billing).
                agent.cancel()
                await stream.aclose()

        return StreamingResponse(
            sse(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"}
        )

    @api.post("/v1/sessions/{sid}/permissions/{rid}")
    async def answer(sid: str, rid: str, body: PermissionAnswer) -> dict[str, Any]:
        ok = manager.get(sid).prompter.respond(rid, Answer(body.allow, body.remember, body.message))
        if not ok:
            raise HTTPException(404, "no pending permission request with that id")
        return {"ok": True}

    @api.post("/v1/sessions/{sid}/cancel")
    async def cancel(sid: str) -> dict[str, Any]:
        manager.get(sid).agent.cancel()
        return {"ok": True}

    @api.get("/v1/sessions/{sid}/transcript")
    async def transcript(sid: str) -> dict[str, Any]:
        return {
            "messages": [
                {"role": m.role, "content": m.content}
                for m in manager.get(sid).agent.session.messages
            ]
        }

    @api.get("/v1/sessions/{sid}/tasks")
    async def tasks(sid: str) -> dict[str, Any]:
        tm = manager.get(sid).agent.session.tasks
        return {
            "tasks": [
                {"id": t.id, "status": t.status, "command": t.command, "exit_code": t.exit_code}
                for t in tm.list()
            ]
        }

    @app.get("/v1/version")
    async def version() -> dict[str, Any]:
        return {
            "protocol": PROTOCOL_VERSION,
            "capabilities": [
                "sessions",
                "stream",
                "background",
                "structured_output",
                "tools",
                "skills",
                "files",
                "permissions",
                "transcript",
                "tasks",
                "fork",
                "export",
                "rewind",
                "context",
                "subagents",
                "questions",
            ],
        }

    @api.get("/v1/sessions/{sid}/events")
    async def events_since(sid: str, after: int = 0) -> dict[str, Any]:
        if after < 0:
            raise HTTPException(422, "after must be >= 0")
        managed = manager.get(sid)
        return {
            "events": [e for e in managed.events if e["seq"] > after],
            "next": managed.events[-1]["seq"] if managed.events else after,
        }

    @api.get("/v1/sessions/{sid}/turns/{turn_id}")
    async def turn_status(sid: str, turn_id: str) -> dict[str, Any]:
        turn = manager.get(sid).turns.get(turn_id)
        if turn is None:
            raise HTTPException(404, f"no turn '{turn_id}'")
        return turn

    @api.post("/v1/sessions/{sid}/tools/{name}")
    async def invoke(sid: str, name: str, body: ToolCall) -> dict[str, Any]:
        agent = manager.get(sid).agent
        if agent.busy:
            raise HTTPException(409, "the session is running a turn")
        if agent.session.tools.get(name) is None:
            raise HTTPException(404, f"no tool '{name}'")
        out = await agent.invoke_tool(name, body.args, approved=body.approved, interactive=False)
        return {"output": out.text, "is_error": out.is_error, "metadata": out.metadata}

    @api.post("/v1/sessions/{sid}/skills/{name}")
    async def run_skill(sid: str, name: str, body: SkillRun) -> dict[str, Any]:
        managed = manager.get(sid)
        if managed.agent.session.skills.get(name) is None:
            raise HTTPException(404, f"no enabled skill '{name}'")
        if managed.agent.busy:
            raise HTTPException(409, "the session is running a turn")
        return {"turn_id": managed.start_background(f"/{name} {body.args}".strip())}

    @api.get("/v1/sessions/{sid}/files")
    async def list_files(sid: str, path: str = ".") -> dict[str, Any]:
        agent = manager.get(sid).agent
        target = _readable(agent, path)
        if not target.is_dir():
            raise HTTPException(400, f"not a directory: {path}")
        entries = sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
        skip = {".git", "node_modules", "__pycache__", ".venv"}
        return {
            "path": str(target),
            "entries": [
                {
                    "name": p.name,
                    "dir": p.is_dir(),
                    "size": p.stat().st_size if p.is_file() else None,
                }
                for p in entries[:1000]
                if p.name not in skip
            ],
        }

    @api.get("/v1/sessions/{sid}/file")
    async def read_file(sid: str, path: str) -> dict[str, Any]:
        agent = manager.get(sid).agent
        target = _readable(agent, path)
        if not target.is_file():
            raise HTTPException(404, f"no such file: {path}")
        limit = agent.session.settings.tools.max_file_bytes
        if target.stat().st_size > limit:
            raise HTTPException(413, "file is over tools.max_file_bytes")
        data = target.read_bytes()
        if b"\x00" in data[:8192]:
            raise HTTPException(415, "binary file")
        agent.session.services.setdefault("read_files", set()).add(str(target))
        return {"path": str(target), "content": data.decode("utf-8", errors="replace")}

    @api.put("/v1/sessions/{sid}/file")
    async def write_file(sid: str, body: FileWrite) -> dict[str, Any]:
        agent = manager.get(sid).agent
        if agent.busy:
            raise HTTPException(409, "the session is running a turn")
        out = await agent.invoke_tool(
            "write_file", {"path": body.path, "content": body.content}, approved=True
        )
        if out.is_error:
            raise HTTPException(
                403 if out.text.startswith(("denied", "blocked")) else 400, out.text
            )
        return {"ok": True, "detail": out.text}

    @app.get("/ide")
    async def ide():
        from fastapi.responses import HTMLResponse

        from praxis.runtime.server.ide import page

        return HTMLResponse(page())

    @api.delete("/v1/sessions/{sid}")
    async def delete(sid: str) -> dict[str, Any]:
        if not await manager.close(sid):
            raise HTTPException(404, f"no session '{sid}'")
        return {"ok": True}

    app.include_router(api)
    return app


def _readable(agent, raw: str):
    """Resolves a path and applies the session's READ permission rules to it."""
    tool = agent.session.tools.get("read_file")
    decision = agent.session.permissions.check(tool, {"path": raw})
    if decision.action != "allow":
        raise HTTPException(403, f"{decision.action}: {decision.reason}")
    path = agent.session.cwd / raw if not Path(raw).is_absolute() else Path(raw)
    return path.resolve()


async def serve_http(loaded: LoadedSettings, model_factory=None) -> int:
    import uvicorn

    manager = SessionManager(loaded, model_factory)
    manager.start()
    cfg = loaded.settings.server
    from praxis.runtime.agent.jobs import run_job_headless
    from praxis.runtime.config import runtime_home
    from praxis.runtime.tasks import Scheduler

    home = runtime_home({"PRAXIS_CODE_HOME": loaded.settings.home} if loaded.settings.home else {})

    async def run(job) -> None:
        await run_job_headless(loaded.settings, Path.cwd(), job)

    scheduler = Scheduler(loaded.settings.scheduler, run, store=home / "schedules.json")
    scheduler.start()
    config = uvicorn.Config(create_app(manager), host=cfg.host, port=cfg.port, log_level="warning")
    server = uvicorn.Server(config)
    try:
        await server.serve()
    finally:
        scheduler.shutdown()
        await manager.stop()
    return 0


__all__ = ["create_app", "serve_http"]
