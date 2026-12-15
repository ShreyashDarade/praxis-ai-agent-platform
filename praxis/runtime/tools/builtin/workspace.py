# ruff: noqa: E501
"""Google Workspace: Gmail, Calendar, Drive, Docs and Sheets, with the person's own account.

Connect once from Settings (your own Google OAuth client, "Desktop app" type): Praxis
opens Google's sign-in in the browser, receives the code on a loopback address, and keeps
only the refresh token, encrypted in the credentials store. Mail is drafted, never sent.
"""

from __future__ import annotations

import base64
import json
import os as _os
import time
from email.message import EmailMessage
from typing import Any

from praxis.runtime.kernel.errors import ToolError
from praxis.runtime.kernel.types import ToolOutput
from praxis.runtime.tools.base import Category, Tool, ToolContext, register_tool

TOKEN_URL = _os.environ.get("PRAXIS_GOOGLE_TOKEN_URL", "https://oauth2.googleapis.com/token")
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
SCOPES = [
    "openid", "email",
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.compose",
    "https://www.googleapis.com/auth/calendar.events",
    "https://www.googleapis.com/auth/drive.readonly",
    "https://www.googleapis.com/auth/documents",
    "https://www.googleapis.com/auth/spreadsheets",
]  # fmt: skip
API = {
    "gmail": "https://gmail.googleapis.com/gmail/v1/users/me",
    "calendar": "https://www.googleapis.com/calendar/v3",
    "drive": "https://www.googleapis.com/drive/v3",
    "docs": "https://docs.googleapis.com/v1",
    "sheets": "https://sheets.googleapis.com/v4",
}
ACTIONS = [
    "gmail_search", "gmail_read", "gmail_draft", "calendar_events", "calendar_create",
    "drive_search", "docs_read", "docs_create", "sheets_read", "sheets_append",
]  # fmt: skip
_TOKENS: dict[str, tuple[str, float]] = {}  # home -> (access token, expiry)


def stored(home: str) -> dict[str, Any] | None:
    from pathlib import Path

    from praxis.runtime.cli.credentials import Credentials

    entry = Credentials(Path(home)).load().get("google")
    if not entry or not entry.get("key"):
        return None
    try:
        return json.loads(entry["key"])
    except ValueError:
        return None


class SignIn:
    """One Google sign-in: PKCE, a one-shot loopback listener, the code exchange."""

    def __init__(self, home: str, client_id: str, client_secret: str) -> None:
        import secrets
        import threading
        from hashlib import sha256
        from http.server import BaseHTTPRequestHandler, HTTPServer
        from urllib.parse import parse_qs, urlencode, urlparse

        self.home, self.client_id, self.client_secret = home, client_id, client_secret
        self.state = secrets.token_urlsafe(24)
        self.verifier = secrets.token_urlsafe(64)
        challenge = (
            base64.urlsafe_b64encode(sha256(self.verifier.encode()).digest()).rstrip(b"=").decode()
        )
        self.result: dict[str, Any] = {"status": "waiting"}
        sign_in = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a: Any) -> None:
                pass

            def do_GET(self) -> None:  # noqa: N802 - http.server API
                q = parse_qs(urlparse(self.path).query)
                if q.get("state", [""])[0] != sign_in.state:
                    self.send_response(400)
                    self.end_headers()
                    self.wfile.write(b"State mismatch.")
                    return  # noqa: E702
                if "code" in q:
                    sign_in.finish(q["code"][0])
                else:
                    sign_in.result = {"status": "failed", "error": q.get("error", ["cancelled"])[0]}
                ok = sign_in.result["status"] == "connected"
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                msg = (
                    "Google is connected to Praxis. You can close this tab."
                    if ok
                    else f"Google sign-in did not finish: {sign_in.result.get('error')}"
                )
                self.wfile.write(
                    f"<!doctype html><title>Praxis</title><p style='font:16px system-ui;margin:3em'>{msg}</p>".encode()
                )
                threading.Thread(target=sign_in.server.shutdown, daemon=True).start()

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.redirect = f"http://127.0.0.1:{self.server.server_port}/"
        self.auth_url = AUTH_URL + "?" + urlencode({
            "client_id": client_id, "redirect_uri": self.redirect, "response_type": "code",
            "scope": " ".join(SCOPES), "access_type": "offline", "prompt": "consent",
            "state": self.state, "code_challenge": challenge, "code_challenge_method": "S256",
        })  # fmt: skip
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def finish(self, code: str) -> None:
        from pathlib import Path

        import httpx

        from praxis.runtime.cli.credentials import Credentials

        try:
            r = httpx.post(TOKEN_URL, data={
                "client_id": self.client_id, "client_secret": self.client_secret, "code": code,
                "code_verifier": self.verifier, "redirect_uri": self.redirect, "grant_type": "authorization_code",
            }, timeout=30)  # fmt: skip
            body = r.json()
            if r.status_code != 200 or not body.get("refresh_token"):
                self.result = {
                    "status": "failed",
                    "error": body.get("error_description")
                    or body.get("error")
                    or f"HTTP {r.status_code}",
                }
                return
            email = ""
            if body.get("id_token"):
                payload = body["id_token"].split(".")[1]
                email = json.loads(base64.urlsafe_b64decode(payload + "==")).get("email", "")
            Credentials(Path(self.home)).set("google", json.dumps({
                "client_id": self.client_id, "client_secret": self.client_secret,
                "refresh_token": body["refresh_token"], "email": email,
            }))  # fmt: skip
            _TOKENS[self.home] = (
                body["access_token"],
                time.time() + float(body.get("expires_in", 3600)),
            )
            self.result = {"status": "connected", "email": email}
        except Exception as exc:  # noqa: BLE001 - reported to the person
            self.result = {"status": "failed", "error": str(exc)}


def connected(home: str | None) -> bool:
    return bool(home) and stored(home) is not None


async def access_token(home: str, client=None) -> str:
    cached = _TOKENS.get(home)
    if cached and cached[1] > time.time() + 60:
        return cached[0]
    info = stored(home)
    if not info:
        raise ToolError("Google is not connected: open Settings and choose Connect Google")
    import httpx

    async with client or httpx.AsyncClient(timeout=30) as http:
        r = await http.post(TOKEN_URL, data={
            "client_id": info["client_id"], "client_secret": info["client_secret"],
            "refresh_token": info["refresh_token"], "grant_type": "refresh_token",
        })  # fmt: skip
    if r.status_code != 200:
        raise ToolError(
            f"Google refused the stored sign-in ({r.status_code}); connect Google again"
        )
    body = r.json()
    _TOKENS[home] = (body["access_token"], time.time() + float(body.get("expires_in", 3600)))
    return body["access_token"]


def _text_of_doc(doc: dict[str, Any]) -> str:
    out = []
    for block in doc.get("body", {}).get("content", []):
        for el in block.get("paragraph", {}).get("elements", []):
            out.append(el.get("textRun", {}).get("content", ""))
    return "".join(out)


def _mail_body(payload: dict[str, Any]) -> str:
    if payload.get("mimeType") == "text/plain" and payload.get("body", {}).get("data"):
        return base64.urlsafe_b64decode(payload["body"]["data"] + "==").decode("utf-8", "replace")
    for part in payload.get("parts", []) or []:
        text = _mail_body(part)
        if text:
            return text
    return ""


@register_tool
class GoogleWorkspace(Tool):
    name = "google_workspace"
    category = Category.NETWORK
    description = (
        "Work in the person's Google account. Actions: gmail_search(query, max), gmail_read(id), "
        "gmail_draft(to, subject, body) (saved as a draft, never sent); calendar_events(days), "
        "calendar_create(summary, start, end, attendees?, description?) with ISO times; "
        "drive_search(query); docs_read(id), docs_create(title, text); "
        "sheets_read(id, range), sheets_append(id, range, rows)."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ACTIONS},
            "query": {"type": "string"}, "max": {"type": "integer"}, "id": {"type": "string"},
            "to": {"type": "string"}, "subject": {"type": "string"}, "body": {"type": "string"},
            "days": {"type": "integer"}, "summary": {"type": "string"}, "start": {"type": "string"},
            "end": {"type": "string"}, "attendees": {"type": "array", "items": {"type": "string"}},
            "description": {"type": "string"}, "title": {"type": "string"}, "text": {"type": "string"},
            "range": {"type": "string"}, "rows": {"type": "array", "items": {"type": "array"}},
        },
        "required": ["action"],
    }  # fmt: skip

    def match_target(self, args: dict[str, Any]) -> str:
        return f"{args.get('action', '')} {args.get('query') or args.get('to') or args.get('summary') or args.get('title') or args.get('id') or ''}".strip()

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
        import httpx

        home = ctx.settings.home
        if not home:
            raise ToolError("this session has no home folder for Google credentials")
        client = ctx.services.get("google_http")  # tests inject a transport here
        token = await access_token(home, client)
        headers = {"Authorization": f"Bearer {token}"}
        action = args["action"]

        def need(*keys: str) -> None:
            missing = [k for k in keys if not args.get(k)]
            if missing:
                raise ToolError(f"{action} needs {', '.join(missing)}")

        async with client or httpx.AsyncClient(timeout=60) as http:

            async def call(method: str, url: str, **kw: Any) -> dict[str, Any]:
                r = await http.request(method, url, headers=headers, **kw)
                if r.status_code >= 400:
                    raise ToolError(f"Google {r.status_code}: {r.text[:300]}")
                return r.json() if r.content else {}

            if action == "gmail_search":
                found = await call(
                    "GET",
                    f"{API['gmail']}/messages",
                    params={
                        "q": args.get("query", ""),
                        "maxResults": min(int(args.get("max") or 10), 25),
                    },
                )
                rows = []
                for m in found.get("messages", []):
                    msg = await call(
                        "GET",
                        f"{API['gmail']}/messages/{m['id']}",
                        params={
                            "format": "metadata",
                            "metadataHeaders": ["From", "Subject", "Date"],
                        },
                    )
                    h = {x["name"]: x["value"] for x in msg.get("payload", {}).get("headers", [])}
                    rows.append(
                        f"{m['id']}  {h.get('Date', '')}  {h.get('From', '')}  {h.get('Subject', '')}\n    {msg.get('snippet', '')}"
                    )
                return ToolOutput("\n".join(rows) or "no messages match")
            if action == "gmail_read":
                need("id")
                msg = await call(
                    "GET", f"{API['gmail']}/messages/{args['id']}", params={"format": "full"}
                )
                h = {x["name"]: x["value"] for x in msg.get("payload", {}).get("headers", [])}
                return ToolOutput(
                    f"From: {h.get('From', '')}\nTo: {h.get('To', '')}\nDate: {h.get('Date', '')}\nSubject: {h.get('Subject', '')}\n\n{_mail_body(msg.get('payload', {}))[:20000]}"
                )
            if action == "gmail_draft":
                need("to", "subject", "body")
                mail = EmailMessage()
                mail["To"], mail["Subject"] = args["to"], args["subject"]
                mail.set_content(args["body"])
                raw = base64.urlsafe_b64encode(mail.as_bytes()).decode()
                draft = await call("POST", f"{API['gmail']}/drafts", json={"message": {"raw": raw}})
                return ToolOutput(f"draft saved ({draft.get('id')}); it was not sent")
            if action == "calendar_events":
                from datetime import UTC, datetime, timedelta

                now = datetime.now(UTC)
                ev = await call("GET", f"{API['calendar']}/calendars/primary/events", params={
                    "timeMin": now.isoformat(), "timeMax": (now + timedelta(days=int(args.get("days") or 7))).isoformat(),
                    "singleEvents": "true", "orderBy": "startTime", "maxResults": 50})  # fmt: skip
                rows = [
                    f"{e.get('start', {}).get('dateTime') or e.get('start', {}).get('date')}  {e.get('summary', '(no title)')}"
                    for e in ev.get("items", [])
                ]
                return ToolOutput("\n".join(rows) or "no events")
            if action == "calendar_create":
                need("summary", "start", "end")
                body = {"summary": args["summary"], "description": args.get("description", ""),
                        "start": {"dateTime": args["start"]}, "end": {"dateTime": args["end"]},
                        "attendees": [{"email": a} for a in args.get("attendees") or []]}  # fmt: skip
                ev = await call("POST", f"{API['calendar']}/calendars/primary/events", json=body)
                return ToolOutput(f"event created: {ev.get('htmlLink', ev.get('id'))}")
            if action == "drive_search":
                q = (args.get("query") or "").replace("'", "\\'")
                files = await call(
                    "GET",
                    f"{API['drive']}/files",
                    params={
                        "q": f"name contains '{q}' and trashed = false",
                        "fields": "files(id,name,mimeType,modifiedTime)",
                        "pageSize": 25,
                    },
                )
                return ToolOutput(
                    "\n".join(
                        f"{f['id']}  {f['name']}  ({f['mimeType']})" for f in files.get("files", [])
                    )
                    or "no files match"
                )
            if action == "docs_read":
                need("id")
                return ToolOutput(
                    _text_of_doc(await call("GET", f"{API['docs']}/documents/{args['id']}"))[:50000]
                    or "(empty document)"
                )
            if action == "docs_create":
                need("title")
                doc = await call("POST", f"{API['docs']}/documents", json={"title": args["title"]})
                if args.get("text"):
                    await call(
                        "POST",
                        f"{API['docs']}/documents/{doc['documentId']}:batchUpdate",
                        json={
                            "requests": [
                                {"insertText": {"location": {"index": 1}, "text": args["text"]}}
                            ]
                        },
                    )
                return ToolOutput(
                    f"document created: https://docs.google.com/document/d/{doc['documentId']}/edit"
                )
            if action == "sheets_read":
                need("id", "range")
                vals = await call(
                    "GET", f"{API['sheets']}/spreadsheets/{args['id']}/values/{args['range']}"
                )
                return ToolOutput(
                    "\n".join("\t".join(map(str, r)) for r in vals.get("values", []))
                    or "(no values)"
                )
            if action == "sheets_append":
                need("id", "range", "rows")
                res = await call(
                    "POST",
                    f"{API['sheets']}/spreadsheets/{args['id']}/values/{args['range']}:append",
                    params={"valueInputOption": "USER_ENTERED"},
                    json={"values": args["rows"]},
                )
                return ToolOutput(
                    f"appended {res.get('updates', {}).get('updatedRows', len(args['rows']))} row(s)"
                )
        raise ToolError(f"unknown action {action!r}")
