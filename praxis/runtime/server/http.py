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

import asyncio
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
    space_id: str | None = None  # start inside a Space: its folder, extra folders and memory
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


class SessionBundle(BaseModel):
    transcript: str = Field(max_length=50_000_000)  # transcript.jsonl text
    meta: dict[str, Any] = Field(default_factory=dict)
    cwd: str | None = None
    keep_id: str | None = None


class TriggerBody(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    prompt: str = Field(min_length=1, max_length=100_000)
    cwd: str | None = None
    mode: str | None = None
    enabled: bool = True


class RewindRequest(BaseModel):
    turn: int = Field(ge=0)
    scope: str = Field(default="both", pattern="^(code|conversation|both)$")
    force: bool = False


class SettingsPatch(BaseModel):
    patch: dict[str, Any]


class KeyBody(BaseModel):
    key: str


class GoogleClient(BaseModel):
    client_id: str
    client_secret: str


class PlatformModels(BaseModel):
    models: dict[str, str]


class PermissionAnswer(BaseModel):
    allow: bool
    remember: bool = False
    message: str = ""
    content: str | None = Field(default=None, max_length=20_000_000)  # edited file content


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
        overrides = dict(body.settings or {})
        cwd = body.cwd
        space = None
        if body.space_id:
            space = spaces_store().get(body.space_id)
            if space is None:
                raise HTTPException(404, f"no space '{body.space_id}'")
            folders = space.get("folders") or []
            cwd = cwd or (folders[0] if folders else None)
            if len(folders) > 1:
                overrides.setdefault("permissions", {})["additional_dirs"] = folders[1:]
        managed = await manager.create(cwd, body.mode, body.resume, overrides=overrides or None)
        s = managed.agent.session
        if space is not None:
            notes = [f"You are working in the Space '{space['name']}'."]
            if space.get("memory"):
                notes.append("Space memory:\n" + space["memory"])
            if space.get("links"):
                notes.append("Space links:\n" + "\n".join(f"- {u}" for u in space["links"]))
            s.extra_context.append("\n\n".join(notes))
            write_meta(s, space_id=space["id"])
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

    @api.get("/v1/sessions/{sid}/mcp")
    async def mcp_status(sid: str) -> dict[str, Any]:
        mcp = manager_of(sid)
        return {"servers": mcp.status() if mcp else []}

    def manager_of(sid: str):
        return manager.get(sid).agent.session.services.get("mcp")

    @api.delete("/v1/sessions/{sid}/approvals")
    async def forget_approvals(sid: str) -> dict[str, Any]:
        """Forget the "always allow" answers given in this session."""
        return {"forgotten": manager.get(sid).agent.session.permissions.forget_session_approvals()}

    @api.get("/v1/registry")
    async def registry() -> dict[str, Any]:
        """Every session this daemon knows, running or stopped (respawnable)."""
        live = set(manager.list())
        out = []
        for sid, entry in manager.registry().items():
            row = {"id": sid, **entry, "status": "running" if sid in live else "stopped"}
            if sid in live:
                row.update(summary(sid))
            out.append(row)
        return {"sessions": out}

    @api.post("/v1/sessions/{sid}/respawn")
    async def respawn(sid: str) -> dict[str, Any]:
        await manager.respawn(sid)
        return summary(sid)

    @api.delete("/v1/registry/{sid}")
    async def forget(sid: str) -> dict[str, Any]:
        await manager.close(sid)
        manager.forget(sid)
        return {"ok": True}

    # -- teleport: move a session between servers ---------------------------------- #

    @api.get("/v1/sessions/{sid}/bundle")
    async def bundle(sid: str) -> dict[str, Any]:
        s = manager.get(sid).agent.session
        text = s.transcript_path.read_text(encoding="utf-8") if s.transcript_path.is_file() else ""
        return {"id": s.id, "transcript": text, "meta": {**read_meta(s), "cwd": str(s.cwd)}}

    @api.post("/v1/import", status_code=201)
    async def import_bundle(body: SessionBundle) -> dict[str, Any]:
        import time as _time

        from praxis.runtime.agent.session import new_session_id
        from praxis.runtime.config import runtime_home

        cfg = manager.settings
        home = runtime_home({"PRAXIS_CODE_HOME": cfg.home} if cfg.home else {})
        sid = body.keep_id or new_session_id()
        target = home / "sessions" / sid
        if target.exists():
            raise HTTPException(409, f"session {sid} already exists here")
        target.mkdir(parents=True)
        (target / "transcript.jsonl").write_text(body.transcript, encoding="utf-8")
        cwd = body.cwd or body.meta.get("cwd")
        meta = {**body.meta, "cwd": cwd, "teleported_at": _time.strftime("%Y-%m-%dT%H:%M:%S")}
        (target / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
        try:
            await manager.create(cwd, None, sid)
        except Exception as exc:
            raise HTTPException(422, f"imported, but could not open it here: {exc}") from exc
        return summary(sid)

    # -- triggers: named prompts started by a webhook or a person --------------------- #

    def triggers_file() -> Path:
        from praxis.runtime.config import runtime_home

        cfg = manager.settings
        return runtime_home({"PRAXIS_CODE_HOME": cfg.home} if cfg.home else {}) / "triggers.json"

    def load_triggers() -> dict[str, dict]:
        try:
            return json.loads(triggers_file().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def save_triggers(data: dict[str, dict]) -> None:
        triggers_file().parent.mkdir(parents=True, exist_ok=True)
        triggers_file().write_text(json.dumps(data, indent=1), encoding="utf-8")

    def public(t: dict) -> dict:
        return {k: v for k, v in t.items() if k != "secret"}

    @api.get("/v1/triggers")
    async def list_triggers() -> dict[str, Any]:
        return {"triggers": [public(t) for t in load_triggers().values()]}

    @api.post("/v1/triggers", status_code=201)
    async def create_trigger(body: TriggerBody) -> dict[str, Any]:
        import secrets as _secrets
        import time as _time

        data = load_triggers()
        tid = "trg_" + _secrets.token_hex(4)
        secret = _secrets.token_urlsafe(24)
        data[tid] = {
            "id": tid,
            **body.model_dump(),
            "secret": secret,
            "runs": 0,
            "created": _time.strftime("%Y-%m-%dT%H:%M:%S"),
            "last_run": None,
        }
        save_triggers(data)
        # The secret is returned once: it authorises POST /v1/hooks/triggers/{id}.
        return {**public(data[tid]), "secret": secret, "webhook": f"/v1/hooks/triggers/{tid}"}

    @api.get("/v1/triggers/{tid}")
    async def get_trigger(tid: str) -> dict[str, Any]:
        t = load_triggers().get(tid)
        if t is None:
            raise HTTPException(404, f"no trigger '{tid}'")
        return public(t)

    @api.patch("/v1/triggers/{tid}")
    async def update_trigger(tid: str, body: dict[str, Any]) -> dict[str, Any]:
        data = load_triggers()
        if tid not in data:
            raise HTTPException(404, f"no trigger '{tid}'")
        for key in ("name", "prompt", "cwd", "mode", "enabled"):
            if key in body:
                data[tid][key] = body[key]
        save_triggers(data)
        return public(data[tid])

    @api.delete("/v1/triggers/{tid}")
    async def delete_trigger(tid: str) -> dict[str, Any]:
        data = load_triggers()
        if data.pop(tid, None) is None:
            raise HTTPException(404, f"no trigger '{tid}'")
        save_triggers(data)
        return {"ok": True}

    async def fire(tid: str, extra: str = "") -> dict[str, Any]:
        import time as _time

        data = load_triggers()
        t = data.get(tid)
        if t is None:
            raise HTTPException(404, f"no trigger '{tid}'")
        if not t.get("enabled", True):
            raise HTTPException(409, "the trigger is disabled")
        managed = await manager.create(t.get("cwd"), t.get("mode"))
        s = managed.agent.session
        set_title(s, f"trigger: {t['name']}")
        turn = managed.start_background(
            t["prompt"] + (f"\n\nEvent payload:\n{extra}" if extra else "")
        )
        t["runs"] = t.get("runs", 0) + 1
        t["last_run"] = _time.strftime("%Y-%m-%dT%H:%M:%S")
        save_triggers(data)
        return {"session_id": s.id, "turn_id": turn}

    @api.post("/v1/triggers/{tid}/run")
    async def run_trigger(tid: str) -> dict[str, Any]:
        return await fire(tid)

    @app.post("/v1/hooks/triggers/{tid}")
    async def webhook_trigger(tid: str, request: Request) -> dict[str, Any]:
        """Public webhook: authorised by the trigger's own secret (X-Praxis-Trigger-Secret)."""
        t = load_triggers().get(tid)
        supplied = request.headers.get("x-praxis-trigger-secret", "")
        if t is None or not hmac.compare_digest(
            supplied.encode(), str(t.get("secret", "")).encode()
        ):
            raise HTTPException(401, "unknown trigger or wrong secret")
        raw = (await request.body())[:20_000].decode("utf-8", errors="replace")
        return await fire(tid, raw)

    # -- spaces --------------------------------------------------------------------- #

    def spaces_store():
        from praxis.runtime.tasks.spaces import SpaceStore

        return SpaceStore(home_dir())

    def home_dir() -> Path:
        from praxis.runtime.config import runtime_home

        cfg = manager.settings
        return runtime_home({"PRAXIS_CODE_HOME": cfg.home} if cfg.home else {})

    @api.get("/v1/spaces")
    async def list_spaces() -> dict[str, Any]:
        return {"spaces": spaces_store().list()}

    @api.post("/v1/spaces", status_code=201)
    async def create_space(body: dict[str, Any]) -> dict[str, Any]:
        try:
            return spaces_store().create(body)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @api.patch("/v1/spaces/{space_id}")
    async def update_space(space_id: str, body: dict[str, Any]) -> dict[str, Any]:
        try:
            return spaces_store().update(space_id, body)
        except KeyError as exc:
            raise HTTPException(404, f"no space '{space_id}'") from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @api.delete("/v1/spaces/{space_id}")
    async def delete_space(space_id: str) -> dict[str, Any]:
        spaces_store().delete(space_id)
        return {"ok": True}

    # -- artifacts --------------------------------------------------------------------- #

    def artifacts():
        from praxis.runtime.tasks.artifacts import ArtifactStore

        return ArtifactStore(home_dir())

    def artifact_view(meta: dict) -> dict:
        return {
            **{k: v for k, v in meta.items() if k != "secret"},
            "url": f"/a/{meta['id']}/{meta['secret']}/",
        }

    @api.get("/v1/artifacts")
    async def list_artifacts() -> dict[str, Any]:
        return {"artifacts": [artifact_view(m) for m in artifacts().list()]}

    @api.get("/v1/artifacts/{aid}")
    async def get_artifact(aid: str) -> dict[str, Any]:
        try:
            store = artifacts()
            return {
                **artifact_view(store.get(aid)),
                "comments": store.comments(aid),
                "db": store.db(aid),
            }
        except (KeyError, OSError) as exc:
            raise HTTPException(404, f"no artifact '{aid}'") from exc

    @api.post("/v1/artifacts/{aid}/comments", status_code=201)
    async def comment_artifact(aid: str, body: dict[str, Any]) -> dict[str, Any]:
        try:
            return artifacts().comment(aid, str(body.get("text", "")))
        except (KeyError, OSError) as exc:
            raise HTTPException(404, f"no artifact '{aid}'") from exc

    @api.delete("/v1/artifacts/{aid}")
    async def delete_artifact(aid: str) -> dict[str, Any]:
        artifacts().delete(aid)
        return {"ok": True}

    from fastapi.responses import HTMLResponse

    @app.get("/a/{aid}/{secret}/")
    async def artifact_page(aid: str, secret: str, v: int | None = None):
        try:
            html = artifacts().page(aid, secret, v)
        except (KeyError, OSError, PermissionError) as exc:
            raise HTTPException(404, "no such artifact") from exc
        # Sandboxed: no access to the console origin's storage even if opened directly.
        return HTMLResponse(
            html,
            headers={"Content-Security-Policy": "sandbox allow-scripts allow-forms allow-popups"},
        )

    def cors(data: Any, status: int = 200) -> JSONResponse:
        return JSONResponse(data, status_code=status, headers={"Access-Control-Allow-Origin": "*"})

    @app.get("/a/{aid}/{secret}/db")
    async def artifact_db_list(aid: str, secret: str):
        try:
            artifacts().check(aid, secret)
            return cors({"keys": sorted(artifacts().db(aid))})
        except (KeyError, OSError, PermissionError):
            return cors({"error": "not found"}, 404)

    @app.get("/a/{aid}/{secret}/db/{key}")
    async def artifact_db_get(aid: str, secret: str, key: str):
        try:
            artifacts().check(aid, secret)
            return cors({"value": artifacts().db(aid).get(key)})
        except (KeyError, OSError, PermissionError):
            return cors({"error": "not found"}, 404)

    @app.put("/a/{aid}/{secret}/db/{key}")
    async def artifact_db_set(aid: str, secret: str, key: str, request: Request):
        try:
            artifacts().check(aid, secret)
            body = await request.json()
            artifacts().db_set(aid, key, body.get("value"))
            return cors({"ok": True})
        except (KeyError, OSError, PermissionError):
            return cors({"error": "not found"}, 404)
        except ValueError as exc:
            return cors({"error": str(exc)}, 413)

    @app.options("/a/{aid}/{secret}/db/{key}")
    async def artifact_db_preflight(aid: str, secret: str, key: str):
        return JSONResponse(
            {},
            headers={
                "Access-Control-Allow-Origin": "*",
                "Access-Control-Allow-Methods": "GET, PUT",
                "Access-Control-Allow-Headers": "Content-Type",
            },
        )

    # -- usage, suggestions, rules, MCP management -------------------------------------- #

    @api.get("/v1/usage")
    async def usage() -> dict[str, Any]:
        from praxis.runtime.models.usage_ledger import UsageLedger

        ledger = UsageLedger(home_dir(), manager.settings)
        cfg = manager.settings.usage
        return {
            "today": ledger.totals(86_400),
            "week": ledger.totals(7 * 86_400),
            "limits": cfg.model_dump(),
        }

    @api.post("/v1/sessions/{sid}/suggestions")
    async def suggestions(sid: str) -> dict[str, Any]:
        """Three short next prompts the user might send (one small model call)."""
        from praxis.runtime.kernel.types import Message
        from praxis.runtime.models.base import ModelRequest

        agent = manager.get(sid).agent
        s = agent.session
        digest = "\n".join(f"{m.role}: {m.text()[:400]}" for m in s.messages[-10:] if m.text())
        if not digest:
            return {"suggestions": []}
        reply = await agent.side_complete(
            ModelRequest(
                system="Suggest the user's three most useful next requests in this coding session. "
                'Answer with ONLY a JSON list of short strings, e.g. ["Run the tests", ...].',
                messages=[Message.user(digest)],
                max_tokens=200,
            )
        )
        text = "".join(b.get("text", "") for b in reply.blocks if b.get("type") == "text")
        try:
            items = json.loads(text[text.index("[") : text.rindex("]") + 1])
        except ValueError:
            items = []
        return {"suggestions": [str(i)[:120] for i in items if str(i).strip()][:3]}

    @api.post("/v1/sessions/{sid}/rules")
    async def add_rule(sid: str, body: dict[str, Any]) -> dict[str, Any]:
        kind, rule = body.get("kind"), str(body.get("rule", "")).strip()
        if kind not in ("allow", "ask", "deny") or not rule:
            raise HTTPException(422, "kind must be allow, ask or deny and rule must be set")
        try:
            manager.get(sid).agent.session.permissions.add_rule(kind, rule)
        except Exception as exc:
            raise HTTPException(422, f"invalid rule: {exc}") from exc
        return manager.get(sid).agent.session.permissions.describe_rules()

    @api.delete("/v1/sessions/{sid}/rules")
    async def remove_rule(sid: str, kind: str, rule: str) -> dict[str, Any]:
        perms = manager.get(sid).agent.session.permissions
        if kind not in ("allow", "ask", "deny") or not perms.remove_rule(kind, rule):
            raise HTTPException(404, "no such rule")
        return perms.describe_rules()

    @api.post("/v1/sessions/{sid}/mcp", status_code=201)
    async def add_mcp(sid: str, body: dict[str, Any]) -> dict[str, Any]:
        from praxis.runtime.agent.commands.integrations import connect_new, save_server
        from praxis.runtime.config.schema import McpServerConfig

        agent = manager.get(sid).agent
        name = str(body.get("name", "")).strip()
        entry = {
            k: body[k] for k in ("type", "command", "args", "env", "url", "headers") if k in body
        }
        try:
            cfg = McpServerConfig.model_validate(entry)
        except Exception as exc:
            raise HTTPException(422, f"invalid server: {exc}") from exc
        if not name:
            raise HTTPException(422, "name is required")
        save_server(agent.session.cwd, name, entry)
        result = await connect_new(agent, name, cfg)
        return {"result": result, "servers": agent.session.services["mcp"].status()}

    @api.delete("/v1/sessions/{sid}/mcp/{name}")
    async def remove_mcp(sid: str, name: str) -> dict[str, Any]:
        agent = manager.get(sid).agent
        result = await agent.commands.dispatch(f"/mcp remove {name}")
        return {"result": result.output}

    @api.post("/v1/sessions/{sid}/mcp/{name}/reconnect")
    async def reconnect_mcp(sid: str, name: str) -> dict[str, Any]:
        agent = manager.get(sid).agent
        result = await agent.commands.dispatch(f"/mcp reconnect {name}")
        return {"result": result.output}

    @api.get("/v1/sessions/{sid}/subagents/{aid}")
    async def subagent_detail(sid: str, aid: str) -> dict[str, Any]:
        rec = manager.get(sid).agent.subagents.find(aid)
        if rec is None:
            raise HTTPException(404, f"no agent '{aid}'")
        return rec

    @api.post("/v1/sessions/{sid}/subagents/{aid}/stop")
    async def subagent_stop(sid: str, aid: str) -> dict[str, Any]:
        stopped = await manager.get(sid).agent.subagents.stop(aid)
        return {"stopped": stopped}

    @api.post("/v1/sessions/{sid}/subagents/{aid}/message")
    async def subagent_message(sid: str, aid: str, body: dict[str, Any]) -> dict[str, Any]:
        result = await manager.get(sid).agent.subagents.send(aid, str(body.get("text", "")))
        return {"result": result}

    @api.get("/v1/sessions/{sid}/state")
    async def session_state(sid: str) -> dict[str, Any]:
        """Everything the workspace shows besides the transcript, in one call."""
        s = manager.get(sid).agent.session
        graph = s.services.get("task_graph")
        monitors = s.services.get("monitors")
        return {
            "goal": s.services.get("goal"),
            "findings": s.services.get("findings") or [],
            "notifications": s.services.get("notifications") or [],
            "task_graph": list(graph.items.values()) if graph else [],
            "monitors": [
                {k: v for k, v in m.items() if k not in ("process", "task")}
                for m in (monitors.monitors.values() if monitors else [])
            ],
            "output_style": s.settings.ui.output_style,
            "brief": s.settings.ui.brief,
            "effort": s.settings.model.effort,
            "theme": s.settings.ui.theme,
        }

    # -- sandbox and EDR ------------------------------------------------------------- #

    @api.get("/v1/sessions/{sid}/sandbox")
    async def get_sandbox(sid: str) -> dict[str, Any]:
        b = manager.get(sid).agent.session.settings.tools.bash
        return {
            "sandbox": b.sandbox,
            "network": b.sandbox_network,
            "distro": b.sandbox_distro,
            "allowed_domains": b.sandbox_allowed_domains,
        }

    @api.patch("/v1/sessions/{sid}/sandbox")
    async def set_sandbox(sid: str, body: dict[str, Any]) -> dict[str, Any]:
        s = manager.get(sid).agent.session
        bash = s.settings.tools.bash
        changes: dict[str, Any] = {}
        if body.get("sandbox") in ("none", "wsl"):
            changes["sandbox"] = body["sandbox"]
        if body.get("network") in ("none", "proxy", "full"):
            changes["sandbox_network"] = body["network"]
        if isinstance(body.get("allowed_domains"), list):
            changes["sandbox_allowed_domains"] = [str(d) for d in body["allowed_domains"]][:100]
        tools = s.settings.tools.model_copy(update={"bash": bash.model_copy(update=changes)})
        s.settings = s.settings.model_copy(update={"tools": tools})
        s.services.pop("sandbox_ready", None)  # domains may have changed: re-run the setup
        return await get_sandbox(sid)

    _edr: dict[str, Any] = {}

    def edr():
        from praxis.runtime.sandbox.edr import EdrManager

        if "m" not in _edr:
            _edr["m"] = EdrManager(home_dir())
        return _edr["m"]

    @api.get("/v1/edr")
    async def edr_status() -> dict[str, Any]:
        import asyncio as _asyncio

        m = edr()
        trusted = await _asyncio.to_thread(m.trusted)
        return {
            "sensors": list(m.status().values()),
            "trusted_keys": trusted,
            "revoked": sorted(m.revoked()),
        }

    @api.post("/v1/edr/trust")
    async def edr_trust(body: dict[str, Any]) -> dict[str, Any]:
        import asyncio as _asyncio
        import tempfile

        key = str(body.get("key", ""))
        if "BEGIN PGP PUBLIC KEY BLOCK" not in key:
            raise HTTPException(422, "paste an ASCII-armored public key")
        with tempfile.NamedTemporaryFile("w", suffix=".asc", delete=False) as fh:
            fh.write(key)
        try:
            fprs = await _asyncio.to_thread(edr().trust, Path(fh.name))
        except Exception as exc:
            raise HTTPException(422, str(exc)) from exc
        finally:
            Path(fh.name).unlink(missing_ok=True)
        return {"fingerprints": fprs}

    @api.post("/v1/edr/revoke")
    async def edr_revoke(body: dict[str, Any]) -> dict[str, Any]:
        edr().revoke(str(body.get("fingerprint", "")))
        return {"revoked": sorted(edr().revoked())}

    @api.post("/v1/edr/sensors", status_code=201)
    async def edr_install(body: dict[str, Any]) -> dict[str, Any]:
        """Installs a sensor from a bundle and detached signature on this machine's disk."""
        import asyncio as _asyncio

        try:
            return await _asyncio.to_thread(
                edr().install,
                str(body["name"]),
                Path(str(body["bundle"])),
                Path(str(body["signature"])),
                str(body["command"]),
                body.get("files") or None,
            )
        except KeyError as exc:
            raise HTTPException(422, f"missing {exc}") from exc
        except Exception as exc:
            raise HTTPException(422, str(exc)) from exc

    @api.post("/v1/edr/sensors/{name}/start")
    async def edr_start(name: str) -> dict[str, Any]:
        try:
            return edr().start(name)
        except Exception as exc:
            raise HTTPException(422, str(exc)) from exc

    @api.post("/v1/edr/sensors/{name}/stop")
    async def edr_stop(name: str) -> dict[str, Any]:
        return {"stopped": edr().stop(name)}

    @api.delete("/v1/edr/sensors/{name}")
    async def edr_remove(name: str) -> dict[str, Any]:
        import asyncio as _asyncio

        await _asyncio.to_thread(edr().remove, name)
        return {"ok": True}

    @api.get("/v1/edr/host")
    async def edr_host(limit: int = 100, suspicious: bool = False) -> dict[str, Any]:
        """Sysmon on this computer: whether it runs, and its recent events."""
        from praxis.runtime.sandbox import sysmon

        state = await asyncio.to_thread(sysmon.status)
        items: list[dict[str, Any]] = []
        error = None
        if state["running"]:
            try:
                items = await asyncio.to_thread(sysmon.events, min(limit, 500), suspicious)
            except Exception as exc:  # noqa: BLE001 - e.g. no read access to the channel
                error = f"could not read the Sysmon log: {exc}"
        return {**state, "events": items, "error": error}

    @api.get("/v1/edr/events")
    async def edr_events(limit: int = 100) -> dict[str, Any]:
        return {"events": edr().events(max(1, min(limit, 1000)))}

    # -- Settings page: model, provider keys and tool switches (app settings layer) ------ #

    def _settings_view() -> dict[str, Any]:
        import shutil

        from praxis.runtime.cli.credentials import PROVIDER_ENV, Credentials

        st = manager.settings
        stored = Credentials(Path(st.home)).load() if st.home else {}
        tools = st.tools
        model_keys = {"provider", "name", "base_url", "effort", "reasoning_effort",
                      "max_budget_usd", "price_input_per_mtok", "price_output_per_mtok",
                      "fast_model", "region", "project_id"}  # fmt: skip
        adb_found = bool(tools.android.adb_path or shutil.which("adb"))

        def hint(name: str) -> str | None:
            value = stored.get(name, {}).get("key")
            return Credentials.mask(value) if value else None

        return {
            "model": st.model.model_dump(include=model_keys),
            "tools": {
                "computer": tools.computer.model_dump(include={"enabled", "max_side"}),
                "android": {**tools.android.model_dump(), "adb_found": adb_found},
                "browser": tools.browser.model_dump(include={"enabled", "headless"}),
                "chrome": tools.chrome.model_dump(),
                "remote": {
                    "hosts": {k: v.model_dump() for k, v in tools.remote.hosts.items()},
                    "ssh_found": bool(shutil.which("ssh")),
                },
            },
            "keys": [
                {
                    "name": name,
                    "env": env,
                    "stored": bool(stored.get(name, {}).get("key")),
                    "hint": hint(name),
                    "in_environment": bool(os.environ.get(env)),
                }
                for name, env in PROVIDER_ENV.items()
            ],
            "sources": {
                k: v
                for k, v in manager.loaded.sources.items()
                if k.split(".")[0] in ("model", "tools")
            },
            "file": str(Path(st.home) / "settings.app.toml") if st.home else None,
            "platform_models": _platform_models(),
        }

    def _platform_models() -> dict[str, Any]:
        """The models tasks, conversations and agents use, by purpose (praxis.llm)."""
        try:
            from praxis.llm.catalogue import DEFAULT_MODEL_MAPPING, _configured_overrides
        except ImportError:  # the runtime installed without the platform
            return {"available": False}
        overrides = _configured_overrides()
        return {
            "available": True,
            "models": {**DEFAULT_MODEL_MAPPING, **overrides},
            "defaults": DEFAULT_MODEL_MAPPING,
            "overridden": sorted(overrides),
        }

    def _platform_file() -> Path:
        return Path(manager.settings.home or ".") / "platform-models.json"

    @api.put("/v1/settings/platform-models")
    async def set_platform_models(body: PlatformModels) -> dict[str, Any]:
        """Saves the per-purpose models and applies them to this process at once."""
        try:
            from praxis.llm.catalogue import DEFAULT_MODEL_MAPPING
            from praxis.llm.providers import provider_for
        except ImportError as exc:
            raise HTTPException(409, "the platform is not part of this server") from exc
        chosen: dict[str, str] = {}
        for purpose, model in body.models.items():
            if purpose not in DEFAULT_MODEL_MAPPING:
                raise HTTPException(422, f"unknown purpose '{purpose}'")
            model = model.strip()
            if not model or model == DEFAULT_MODEL_MAPPING[purpose]:
                continue
            try:
                provider_for(model)
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
            chosen[purpose] = model
        _platform_file().parent.mkdir(parents=True, exist_ok=True)
        _platform_file().write_text(json.dumps(chosen, indent=2), encoding="utf-8")
        os.environ["PRAXIS_LLM_MODEL_OVERRIDES"] = json.dumps(chosen)
        return _settings_view()

    @api.get("/v1/settings")
    async def get_settings() -> dict[str, Any]:
        return _settings_view()

    @api.patch("/v1/settings")
    async def patch_settings(body: SettingsPatch) -> dict[str, Any]:
        from praxis.runtime.config import appfile, load_settings

        home = manager.settings.home
        if not home:
            raise HTTPException(409, "this server has no home folder for settings")
        try:
            merged = appfile.merge_patch(appfile.read(home), body.patch)
            previous = (
                appfile.path(home).read_text(encoding="utf-8")
                if appfile.path(home).is_file()
                else None
            )
            appfile.write(home, merged)
            try:
                loaded = load_settings(manager.loaded.cwd, overrides=manager.loaded.overrides)
            except ConfigError:
                if previous is None:
                    appfile.path(home).unlink(missing_ok=True)
                else:
                    appfile.path(home).write_text(previous, encoding="utf-8")
                raise
        except ConfigError as exc:
            raise HTTPException(422, str(exc)) from exc
        manager.loaded = loaded  # new sessions use it; running ones keep theirs
        return _settings_view()

    async def _key_for(provider: str) -> str | None:
        from praxis.runtime.cli.credentials import PROVIDER_ENV, Credentials

        stored = Credentials(Path(manager.settings.home)).load().get(provider, {}).get("key")
        return stored or os.environ.get(PROVIDER_ENV[provider])

    async def _adopt_models(provider: str, models: list[dict[str, Any]]) -> str | None:
        """After a key checks out: models that no saved key can run switch to this key's
        recommended model, so a first key works without choosing anything. Choices that
        still work (their provider has a saved key) are left alone."""
        from praxis.runtime.cli.credentials import Credentials
        from praxis.runtime.config import appfile, load_settings
        from praxis.runtime.models import catalog

        pick = catalog.recommended(provider, models)
        if not pick:
            return None
        saved = {
            k for k, v in Credentials(Path(manager.settings.home)).load().items() if v.get("key")
        }

        def runnable(model_provider: str) -> bool:
            return model_provider in saved

        changed = False
        current = manager.settings.model
        if current.provider in ("openai", "anthropic") and not runnable(current.provider):
            home = manager.settings.home
            merged = appfile.merge_patch(
                appfile.read(home), {"model": {"provider": provider, "name": pick}}
            )
            appfile.write(home, merged)
            manager.loaded = load_settings(manager.loaded.cwd, overrides=manager.loaded.overrides)
            changed = True
        try:
            from praxis.llm.catalogue import DEFAULT_MODEL_MAPPING, _configured_overrides
            from praxis.llm.providers import provider_for
        except ImportError:
            return pick if changed else None
        purposes = {**DEFAULT_MODEL_MAPPING, **_configured_overrides()}

        def model_runnable(model_id: str) -> bool:
            try:
                return runnable(provider_for(model_id))
            except ValueError:
                return True  # bedrock/vertex or a gateway id: leave it be

        stale = {p for p, m in purposes.items() if not model_runnable(m)}
        if stale:
            chosen = {p: (pick if p in stale else m) for p, m in purposes.items()}
            chosen = {p: m for p, m in chosen.items() if m != DEFAULT_MODEL_MAPPING.get(p)}
            _platform_file().parent.mkdir(parents=True, exist_ok=True)
            _platform_file().write_text(json.dumps(chosen, indent=2), encoding="utf-8")
            os.environ["PRAXIS_LLM_MODEL_OVERRIDES"] = json.dumps(chosen)
            changed = True
        return pick if changed else None

    @api.get("/v1/models")
    async def available_models(fresh: bool = False) -> dict[str, Any]:
        """The chat models each provider key can use, for the Settings menus."""
        from praxis.runtime.models import catalog

        out: dict[str, Any] = {}
        for provider in ("openai", "anthropic"):
            key = await _key_for(provider)
            if not key:
                out[provider] = {"available": False, "models": [], "error": None}
                continue
            try:
                models = await catalog.list_models(provider, key, fresh=fresh)
                out[provider] = {"available": True, "models": models, "error": None}
            except (catalog.KeyRejected, catalog.ProviderUnreachable) as exc:
                out[provider] = {"available": False, "models": [], "error": str(exc)}
        return {"providers": out}

    @api.put("/v1/credentials/{name}")
    async def set_credential(name: str, body: KeyBody, verify: bool = True) -> dict[str, Any]:
        from praxis.runtime.cli.credentials import FILLED, OVERRIDDEN, PROVIDER_ENV, Credentials

        if name not in PROVIDER_ENV:
            raise HTTPException(404, f"unknown key {name!r}")
        key = body.key.strip()
        if len(key) < 8 or any(c.isspace() for c in key):
            raise HTTPException(422, "that does not look like an API key")
        models: list[dict[str, Any]] | None = None
        if verify and name in ("openai", "anthropic"):
            from praxis.runtime.models import catalog

            try:
                models = await catalog.list_models(name, key, fresh=True)
            except catalog.KeyRejected as exc:
                raise HTTPException(422, f"Not saved: {exc}") from exc
            except catalog.ProviderUnreachable as exc:
                raise HTTPException(
                    503, f"Could not check the key: {exc}. Save it without checking, or try again."
                ) from exc
        Credentials(Path(manager.settings.home)).set(name, key)
        var = PROVIDER_ENV[name]
        if var not in FILLED and var in os.environ:
            OVERRIDDEN[var] = os.environ[var]  # the person's own variable: restored on removal
        os.environ[var] = key  # takes effect for new sessions now
        FILLED.add(var)
        applied = await _adopt_models(name, models) if models else None
        return {**_settings_view(), "models": models, "applied": applied}

    @api.delete("/v1/credentials/{name}")
    async def delete_credential(name: str) -> dict[str, Any]:
        from praxis.runtime.cli.credentials import FILLED, OVERRIDDEN, PROVIDER_ENV, Credentials

        if name not in PROVIDER_ENV:
            raise HTTPException(404, f"unknown key {name!r}")
        Credentials(Path(manager.settings.home)).remove(name)
        var = PROVIDER_ENV[name]
        if var in FILLED:  # only forget what the store itself filled in
            if var in OVERRIDDEN:
                os.environ[var] = OVERRIDDEN.pop(var)
            else:
                os.environ.pop(var, None)
            FILLED.discard(var)
        return _settings_view()

    # -- Native dictation (offline Windows speech recognizer) --------------------------- #

    @api.post("/v1/dictation/start")
    async def dictation_start() -> dict[str, Any]:
        from praxis.runtime.server.dictation import DICTATION

        try:
            DICTATION.start(os.environ.get("PRAXIS_DICTATION_CULTURE", "en-US"),
                            os.environ.get("PRAXIS_DICTATION_WAV"))  # fmt: skip
        except (RuntimeError, OSError) as exc:
            raise HTTPException(422, str(exc)) from exc
        for _ in range(60):  # wait until it listens or says why it cannot
            state = DICTATION.take()
            if state["ready"] or state["error"] or not state["running"]:
                break
            await asyncio.sleep(0.1)
        if state["error"]:
            DICTATION.stop()
            raise HTTPException(422, state["error"])
        return state

    @api.get("/v1/dictation")
    async def dictation_poll(since: int = 0) -> dict[str, Any]:
        from praxis.runtime.server.dictation import DICTATION

        return DICTATION.take(since)

    @api.post("/v1/dictation/stop")
    async def dictation_stop() -> dict[str, Any]:
        from praxis.runtime.server.dictation import DICTATION

        DICTATION.stop()
        return DICTATION.take()

    # -- Editors: install the VS Code extension and tell it how to start this runtime ---- #

    def _launch_file() -> Path:
        base = os.environ.get("PRAXIS_DESKTOP_HOME") or str(
            Path(os.environ.get("LOCALAPPDATA", Path.home() / ".local" / "share")) / "Praxis"
        )
        return Path(base) / "ide-launch.json"

    EDITORS = {  # VS Code and its forks all take --install-extension
        "VS Code": ("code",),
        "VS Code Insiders": ("code-insiders",),
        "Cursor": ("cursor",),
        "Antigravity IDE": ("antigravity-ide", "antigravity"),
        "Windsurf": ("windsurf",),
    }

    def _editors() -> dict[str, str]:
        import shutil

        local = Path(os.environ.get("LOCALAPPDATA", ""))
        found: dict[str, str] = {}
        for name, clis in EDITORS.items():
            for cli in clis:
                path = shutil.which(cli)
                if not path and local.is_dir():  # installed but not on PATH
                    hits = list((local / "Programs").glob(f"*/bin/{cli}.cmd"))
                    path = str(hits[0]) if hits else None
                if path:
                    found[name] = path
                    break
        return found

    def _code_cli() -> str | None:
        return next(iter(_editors().values()), None)

    def _code_args() -> list[str]:
        # A portable VS Code (or a test) keeps its extensions somewhere else.
        folder = os.environ.get("PRAXIS_VSCODE_EXTENSIONS_DIR")
        return ["--extensions-dir", folder] if folder else []

    async def _editor_rows() -> list[dict[str, Any]]:
        import subprocess

        rows = []
        for name, cli in _editors().items():
            try:
                out = await asyncio.to_thread(
                    subprocess.run, [cli, *_code_args(), "--list-extensions"],
                    capture_output=True, text=True, timeout=60,
                )  # fmt: skip
                installed = "praxis.praxis-code" in out.stdout.lower()
            except (OSError, subprocess.TimeoutExpired):
                installed = False
            rows.append({"name": name, "cli": cli, "installed": installed})
        return rows

    @api.get("/v1/editor")
    async def editor_status() -> dict[str, Any]:
        rows = await _editor_rows()
        return {
            "editors": rows,
            "code_cli": rows[0]["cli"] if rows else None,
            "installed": any(r["installed"] for r in rows),
            "launch_file": str(_launch_file()),
            "launch_ready": _launch_file().is_file(),
        }

    @api.post("/v1/editor/install")
    async def editor_install() -> dict[str, Any]:
        import subprocess
        import sys as _sys

        import praxis as _pkg

        editors = _editors()
        if not editors:
            raise HTTPException(
                422, "No VS Code-style editor was found (VS Code, Cursor, Antigravity, Windsurf)."
            )
        python = Path(_sys.executable).with_name("python.exe")
        spec = {
            "command": str(python if python.is_file() else Path(_sys.executable)),
            "args": ["-s", "-m", "praxis.runtime", "serve", "--stdio"],
            "env": {
                "PYTHONPATH": str(Path(_pkg.__file__).resolve().parent.parent),
                "PRAXIS_CODE_HOME": str(manager.settings.home or ""),
                "PYTHONNOUSERSITE": "1",
            },
        }
        target = _launch_file()
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(spec, indent=2), encoding="utf-8")
        vsix = Path(__file__).parent / "static" / "praxis-code.vsix"
        failures = []
        for name, cli in editors.items():
            out = await asyncio.to_thread(
                subprocess.run, [cli, *_code_args(), "--install-extension", str(vsix), "--force"],
                capture_output=True, text=True, timeout=180,
            )  # fmt: skip
            if out.returncode != 0:
                failures.append(f"{name}: {(out.stderr or out.stdout).strip()[-200:]}")
        if failures and len(failures) == len(editors):
            raise HTTPException(422, "; ".join(failures))
        return {**(await editor_status()), "failures": failures}

    # -- Browser bridge: the person's own Chrome / Edge through the Praxis extension ----- #

    def _bridge():
        from praxis.runtime.browser.bridge import BrowserBridge

        if not manager.settings.home:
            raise HTTPException(409, "this server has no home folder for the browser bridge")
        return BrowserBridge.for_home(manager.settings.home)

    def _browser_view() -> dict[str, Any]:
        from praxis.runtime.browser import install as browser_install

        bridge = _bridge()
        return {
            **bridge.status(),
            **browser_install.status(manager.settings.home),
            "enabled": manager.settings.tools.chrome.enabled,
            "events": bridge.events[-10:],
        }

    @api.get("/v1/browser")
    async def browser_status() -> dict[str, Any]:
        if manager.settings.tools.chrome.enabled:
            _bridge().start()
        return _browser_view()

    @api.post("/v1/browser/install")
    async def browser_connect() -> dict[str, Any]:
        """Registers the native host, copies the extension, enables the tools, starts the bridge."""
        from praxis.runtime.browser import install as browser_install
        from praxis.runtime.config import appfile, load_settings

        home = manager.settings.home
        result = browser_install.install(home)
        merged = appfile.merge_patch(appfile.read(home), {"tools": {"chrome": {"enabled": True}}})
        appfile.write(home, merged)
        manager.loaded = load_settings(manager.loaded.cwd, overrides=manager.loaded.overrides)
        _bridge().start()
        return {**_browser_view(), "installed_now": result}

    @api.post("/v1/browser/uninstall")
    async def browser_disconnect() -> dict[str, Any]:
        from praxis.runtime.browser import install as browser_install
        from praxis.runtime.config import appfile, load_settings

        home = manager.settings.home
        removed = browser_install.uninstall(home)
        merged = appfile.merge_patch(appfile.read(home), {"tools": {"chrome": {"enabled": False}}})
        appfile.write(home, merged)
        manager.loaded = load_settings(manager.loaded.cwd, overrides=manager.loaded.overrides)
        _bridge().stop()
        return {**_browser_view(), "removed": removed}

    @api.post("/v1/browser/switch/{link_id}")
    async def browser_switch(link_id: str) -> dict[str, Any]:
        try:
            _bridge().switch(link_id)
        except KeyError as exc:
            raise HTTPException(404, "no such browser") from exc
        return _browser_view()

    # -- Google Workspace: connect with the person's own OAuth client ------------------- #

    _google: dict[str, Any] = {}

    def _google_view() -> dict[str, Any]:
        from praxis.runtime.tools.builtin.workspace import stored

        info = stored(manager.settings.home) if manager.settings.home else None
        flow = _google.get("flow")
        return {
            "connected": info is not None,
            "email": (info or {}).get("email") or None,
            "signin": flow.result if flow else None,
        }

    @api.get("/v1/google")
    async def google_status() -> dict[str, Any]:
        return _google_view()

    @api.post("/v1/google/connect")
    async def google_connect(body: GoogleClient) -> dict[str, Any]:
        from praxis.runtime.tools.builtin.workspace import SignIn

        if not body.client_id.strip().endswith(".apps.googleusercontent.com"):
            raise HTTPException(
                422, "that is not a Google OAuth client ID (it ends in .apps.googleusercontent.com)"
            )
        flow = SignIn(
            str(manager.settings.home), body.client_id.strip(), body.client_secret.strip()
        )
        _google["flow"] = flow
        if os.environ.get("PRAXIS_DESKTOP") == "1":
            import webbrowser

            webbrowser.open(flow.auth_url)  # the system browser, where the person is signed in
        return {**_google_view(), "auth_url": flow.auth_url}

    @api.delete("/v1/google")
    async def google_disconnect() -> dict[str, Any]:
        from praxis.runtime.cli.credentials import Credentials
        from praxis.runtime.tools.builtin import workspace

        Credentials(Path(manager.settings.home)).remove("google")
        workspace._TOKENS.pop(str(manager.settings.home), None)
        _google.pop("flow", None)
        return _google_view()

    # -- Praxis Buddy (Bluetooth LE approvals) ----------------------------------------- #

    _buddy: dict[str, Any] = {}

    @api.get("/v1/buddy")
    async def buddy_status() -> dict[str, Any]:
        core = _buddy.get("core")
        radio = _buddy.get("radio")
        return {
            "running": bool(radio and radio.provider is not None),
            "pin": core.pin if core else None,
            "advertising": radio.status() if radio else None,
            "pending": core.pending() if core else [],
            "decisions": core.decisions[-20:] if core else [],
            "locked": core.locked if core else False,
        }

    @api.post("/v1/buddy/start")
    async def buddy_start() -> dict[str, Any]:
        from praxis.runtime.server.buddy import BuddyCore, BuddyRadio

        if _buddy.get("radio") and _buddy["radio"].provider is not None:
            return await buddy_status()
        core = BuddyCore(manager)
        radio = BuddyRadio(core)
        try:
            await radio.start()
        except Exception as exc:
            raise HTTPException(422, f"Bluetooth peripheral could not start: {exc}") from exc
        _buddy.update(core=core, radio=radio)
        return await buddy_status()

    @api.post("/v1/buddy/stop")
    async def buddy_stop() -> dict[str, Any]:
        radio = _buddy.pop("radio", None)
        _buddy.pop("core", None)
        if radio:
            radio.stop()
        return {"running": False}

    @app.get("/buddy")
    async def buddy_page():
        page = Path(__file__).parent / "static" / "buddy.html"
        return HTMLResponse(page.read_text(encoding="utf-8"))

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
        ok = manager.get(sid).prompter.respond(
            rid, Answer(body.allow, body.remember, body.message, body.content)
        )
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
    # Platform models saved on the Settings page survive a restart of any host process.
    if "PRAXIS_LLM_MODEL_OVERRIDES" not in os.environ and _platform_file().is_file():
        os.environ["PRAXIS_LLM_MODEL_OVERRIDES"] = _platform_file().read_text(encoding="utf-8")

    if manager.settings.tools.chrome.enabled and manager.settings.home:
        from praxis.runtime.browser.bridge import BrowserBridge

        BrowserBridge.for_home(manager.settings.home).start()  # browsers reconnect on their own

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
