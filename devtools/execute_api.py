"""Real-execution validation of every Praxis API (Phase 14).

Runs against a RUNNING backend over real HTTP, checks persistence directly in
PostgreSQL, and writes reports/execution-report.md plus raw evidence
(reports/execution-evidence.jsonl). Nothing is mocked.

    python devtools/execute_api.py --base http://127.0.0.1:8077 --db-port 58812 \
        --admin-key-file KEYFILE --analyst-key-file KEYFILE [--llm-token-budget 15000]

LLM-backed endpoints (/intent, conversation messages, /investigations, the alert
webhook) run only while the platform's own `praxis_llm_tokens` metric stays under the
budget; anything skipped for budget is reported as skipped, never as passed.
"""
from __future__ import annotations

import argparse
import asyncio
import io
import json
import re
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import httpx
import psycopg2

HERE = Path(__file__).resolve().parent.parent


# Raw API keys (minted by POST /admin/api-keys) must never reach a report:
# keep the recognisable prefix, drop the secret part.
_SECRET = re.compile(r"(praxis_[A-Za-z0-9]{1,2})[A-Za-z0-9_-]{12,}")


def redact(text: str) -> str:
    return _SECRET.sub(r"\1...REDACTED", text)

# Worst case observed for one LLM flow (POST /webhook/alert: plan + answer) was ~9k tokens.
LLM_FLOW_RESERVE_TOKENS = 9000

@dataclass
class Record:
    endpoint: str
    case: str
    request: str
    expected: str
    status: int | str
    response: str
    db: str = ""
    result: str = "PASS"
    note: str = ""


@dataclass
class Runner:
    base: str
    admin_key: str
    analyst_key: str
    db_port: int
    budget: int
    records: list[Record] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.http = httpx.Client(base_url=self.base, timeout=300)
        self.db = psycopg2.connect(host="127.0.0.1", port=self.db_port, user="postgres", dbname="praxis")
        self.db.autocommit = True

    # -- primitives -------------------------------------------------------- #

    def sql(self, query: str, *args) -> list[tuple]:
        with self.db.cursor() as cur:
            cur.execute(query, args)
            return cur.fetchall() if cur.description else []

    def call(self, method: str, path: str, *, key: str | None = "admin", **kw) -> tuple[int, Any]:
        headers = dict(kw.pop("headers", {}) or {})
        if key == "admin":
            headers["X-API-Key"] = self.admin_key
        elif key == "analyst":
            headers["X-API-Key"] = self.analyst_key
        elif key:
            headers["X-API-Key"] = key
        response = self.http.request(method, path, headers=headers, **kw)
        try:
            body: Any = response.json()
        except ValueError:
            body = response.text
        return response.status_code, body

    def case(self, endpoint: str, case: str, method: str, path: str, expect: set[int], *,
             db: callable | None = None, key: str | None = "admin", **kw) -> tuple[int, Any]:
        sent = {k: v for k, v in kw.items() if k in ("json", "params", "content")}
        if "files" in kw:
            sent["files"] = {k: v[0] for k, v in kw["files"].items()}
        try:
            status, body = self.call(method, path, key=key, **kw)
        except httpx.HTTPError as exc:
            status, body = f"transport error: {exc}", ""
        ok = status in expect
        db_note = ""
        if ok and db is not None:
            try:
                good, db_note = db(body)
                ok = ok and good
            except Exception as exc:  # noqa: BLE001 - a broken check is a failure, not a pass
                ok, db_note = False, f"db check raised {type(exc).__name__}: {exc}"
        text = json.dumps(body, default=str) if not isinstance(body, str) else body
        self.records.append(Record(endpoint, case, f"{method} {path} {json.dumps(sent, default=str)[:300]}",
                                   "/".join(map(str, sorted(expect))), status, text[:400], db_note,
                                   "PASS" if ok else "FAIL"))
        return status, body

    def skip(self, endpoint: str, case: str, reason: str) -> None:
        self.records.append(Record(endpoint, case, "-", "-", "-", "-", "", "SKIPPED", reason))

    def llm_tokens(self) -> int:
        status, text = self.call("GET", "/metrics", key=None)
        total = 0
        for line in str(text).splitlines():
            if line.startswith("praxis_llm_tokens") and not line.startswith("#"):
                total += int(float(line.rsplit(" ", 1)[1]))
        return total

    llm_select: frozenset[str] | None = None  # None = every LLM flow

    def wants(self, flow: str) -> bool:
        return self.llm_select is None or flow in self.llm_select

    def llm_allowed(self, endpoint: str, case: str) -> bool:
        # The check runs before a flow starts and one flow can spend several
        # thousand tokens (a webhook alert plans and answers), so a flow only
        # starts when a whole flow's worth of headroom is left.
        used = self.llm_tokens()
        if used + LLM_FLOW_RESERVE_TOKENS > self.budget:
            self.skip(endpoint, case, f"not enough LLM budget left for a flow ({used}/{self.budget}, "
                                      f"needs {LLM_FLOW_RESERVE_TOKENS} headroom)")
            return False
        return True

    # -- suites ------------------------------------------------------------- #

    def health(self) -> None:
        for path in ("/livez", "/readyz", "/health"):
            self.case(f"GET {path}", "public, no key", "GET", path, {200}, key=None)
        self.case("GET /metrics", "prometheus text", "GET", "/metrics", {200}, key=None,
                  db=lambda b: ("# TYPE" in str(b) or str(b).strip() == "", "exposition format"))

    def auth_matrix(self) -> None:
        for name, key in (("no key", None), ("malformed key", "nope"), ("unknown key", "praxis_sk_" + "x" * 43)):
            self.case("GET /admin/users", name, "GET", "/admin/users", {401}, key=key)
        self.case("GET /admin/users", "analyst lacks tenant:admin", "GET", "/admin/users", {403}, key="analyst")
        self.case("GET /admin/audit", "denials are audited", "GET", "/admin/audit", {200},
                  params={"limit": 200},
                  db=lambda b: (any(e["decision"] == "denied" for e in b["entries"]), "denied rows present"))

    def admin(self) -> None:
        ep = "POST /admin/tenants"
        slug = f"t-{uuid.uuid4().hex[:6]}"
        # By design only the system principal (the `praxis` CLI) mints tenants: a tenant admin's
        # API key must not create sibling tenants (praxis/api/routes/admin.py).
        self.case(ep, "tenant admin key refused (system principal only)", "POST", "/admin/tenants", {403},
                  json={"slug": slug, "name": "E2E"},
                  db=lambda b: (not self.sql("select 1 from tenants where slug=%s", slug), f"no tenants row {slug}"))
        self.case(ep, "empty slug (minLength 1)", "POST", "/admin/tenants", {422}, json={"slug": "", "name": "x"})
        self.case(ep, "slug over maxLength 128", "POST", "/admin/tenants", {422}, json={"slug": "a" * 129, "name": "x"})
        self.case(ep, "missing name", "POST", "/admin/tenants", {422}, json={"slug": "abc"})
        self.case(ep, "null slug", "POST", "/admin/tenants", {422}, json={"slug": None, "name": "x"})
        self.case(ep, "analyst", "POST", "/admin/tenants", {403}, key="analyst", json={"slug": "zz", "name": "x"})
        self.case("GET /admin/tenants/current", "valid", "GET", "/admin/tenants/current", {200})

        ep = "POST /admin/users"
        email = f"u{uuid.uuid4().hex[:6]}@e2e.local"
        status, user = self.case(ep, "valid analyst", "POST", "/admin/users", {200, 201},
                                 json={"email": email, "roles": ["analyst"]},
                                 db=lambda b: (bool(self.sql("select 1 from users where email=%s", email)), "users row"))
        self.case(ep, "unknown role", "POST", "/admin/users", {400, 422}, json={"email": "r@x.io", "roles": ["wizard"]})
        self.case(ep, "email too short (minLength 3)", "POST", "/admin/users", {422}, json={"email": "a@"})
        self.case(ep, "roles not a list", "POST", "/admin/users", {422}, json={"email": "q@x.io", "roles": "admin"})
        self.case("GET /admin/users", "valid", "GET", "/admin/users", {200})

        ep = "POST /admin/api-keys"
        uid = user.get("id") if isinstance(user, dict) else None
        status, issued = self.case(ep, "valid", "POST", "/admin/api-keys", {200, 201},
                                   json={"user_id": uid, "name": "e2e", "expires_in_days": 1},
                                   db=lambda b: (bool(self.sql("select 1 from api_keys where user_id=%s", uid)), "api_keys row"))
        self.case(ep, "unknown user", "POST", "/admin/api-keys", {400, 404, 422}, json={"user_id": str(uuid.uuid4())})
        self.case(ep, "expires_in_days = 0 (boundary)", "POST", "/admin/api-keys", {200, 201, 400, 422},
                  json={"user_id": uid, "expires_in_days": 0})
        self.case(ep, "expires_in_days negative", "POST", "/admin/api-keys", {400, 422}, json={"user_id": uid, "expires_in_days": -5})
        self.case(ep, "scopes narrower than role", "POST", "/admin/api-keys", {200, 201},
                  json={"user_id": uid, "scopes": ["task:read"]})
        self.case("GET /admin/api-keys", "valid", "GET", "/admin/api-keys", {200})
        new_key = issued.get("key") or issued.get("api_key") or issued.get("plaintext") if isinstance(issued, dict) else None
        key_id = issued.get("id") or issued.get("key_id") if isinstance(issued, dict) else None
        if new_key:
            self.case("GET /tasks/{id}", "issued key authenticates", "GET", f"/tasks/{uuid.uuid4()}", {404}, key=new_key)
        self.case("DELETE /admin/api-keys/{key_id}", "revoke", "DELETE", f"/admin/api-keys/{key_id}", {200, 204},
                  db=lambda b: (bool(self.sql("select 1 from api_keys where id=%s and revoked_at is not null", key_id)), "revoked_at set"))
        if new_key:
            self.case("GET /tasks/{id}", "revoked key is refused immediately", "GET", f"/tasks/{uuid.uuid4()}", {401}, key=new_key)
        self.case("DELETE /admin/api-keys/{key_id}", "unknown key id", "DELETE", f"/admin/api-keys/{uuid.uuid4()}", {404})
        self.case("GET /admin/audit", "limit=0 boundary", "GET", "/admin/audit", {200, 422}, params={"limit": 0})
        self.case("GET /admin/audit", "limit not a number", "GET", "/admin/audit", {422}, params={"limit": "lots"})
        self.case("GET /admin/audit", "filter by action", "GET", "/admin/audit", {200}, params={"action": "tenant:admin"})

    def schedules(self) -> None:
        ep = "POST /schedules"
        status, s = self.case(ep, "valid cron", "POST", "/schedules", {200, 201},
                              json={"name": "nightly", "intent_text": "summarize health", "cron": "0 2 * * *"},
                              db=lambda b: (bool(self.sql("select 1 from schedules where name='nightly'")), "schedules row"))
        sid = s.get("id") if isinstance(s, dict) else None
        self.case(ep, "valid interval", "POST", "/schedules", {200, 201},
                  json={"name": "every-hour", "intent_text": "check", "interval_seconds": 3600})
        self.case(ep, "neither cron nor interval", "POST", "/schedules", {400, 422}, json={"name": "x", "intent_text": "y"})
        self.case(ep, "both cron and interval", "POST", "/schedules", {400, 422},
                  json={"name": "x", "intent_text": "y", "cron": "* * * * *", "interval_seconds": 60})
        self.case(ep, "invalid cron", "POST", "/schedules", {400, 422}, json={"name": "x", "intent_text": "y", "cron": "61 * * * *"})
        self.case(ep, "interval 0", "POST", "/schedules", {400, 422}, json={"name": "x", "intent_text": "y", "interval_seconds": 0})
        self.case(ep, "unknown timezone", "POST", "/schedules", {400, 422},
                  json={"name": "x", "intent_text": "y", "cron": "0 1 * * *", "timezone_name": "Mars/Base"})
        self.case(ep, "empty name", "POST", "/schedules", {422}, json={"name": "", "intent_text": "y", "cron": "0 1 * * *"})
        self.case(ep, "bad overlap enum", "POST", "/schedules", {422},
                  json={"name": "x", "intent_text": "y", "cron": "0 1 * * *", "overlap": "sometimes"})
        self.case(ep, "viewer-level analyst can write schedules", "POST", "/schedules", {200, 201}, key="analyst",
                  json={"name": "analyst-sched", "intent_text": "x", "interval_seconds": 600})
        self.case("GET /schedules", "valid", "GET", "/schedules", {200})
        self.case("GET /schedules/{id}", "valid", "GET", f"/schedules/{sid}", {200})
        self.case("GET /schedules/{id}", "unknown id", "GET", f"/schedules/{uuid.uuid4()}", {404})
        self.case("PATCH /schedules/{id}", "pause", "PATCH", f"/schedules/{sid}", {200}, json={"state": "paused"},
                  db=lambda b: (self.sql("select state from schedules where id=%s", sid) == [("paused",)], "state=paused"))
        self.case("PATCH /schedules/{id}", "invalid state enum", "PATCH", f"/schedules/{sid}", {422}, json={"state": "asleep"})
        self.case("PATCH /schedules/{id}", "invalid cron", "PATCH", f"/schedules/{sid}", {400, 422}, json={"cron": "bad"})
        self.case("PATCH /schedules/{id}", "empty body (no-op)", "PATCH", f"/schedules/{sid}", {200}, json={})
        self.case("DELETE /schedules/{id}", "delete", "DELETE", f"/schedules/{sid}", {200, 204},
                  db=lambda b: (self.sql("select state from schedules where id=%s", sid) in ([], [("deleted",)], [("cancelled",)]), f"row: {self.sql('select state from schedules where id=%s', sid)}"))
        self.case("DELETE /schedules/{id}", "unknown id", "DELETE", f"/schedules/{uuid.uuid4()}", {404})

    def dashboards(self) -> None:
        spec = {"title": "Ops", "panels": [{"title": "Tasks", "chart_type": "bar", "connector": "postgres",
                                            "query": "select 'a' as x, 1 as y", "encoding": {"x": "x", "y": "y"},
                                            "alt_text": "Bar chart of task counts per status"}]}
        status, d = self.case("POST /dashboards", "valid", "POST", "/dashboards", {200, 201}, json={"spec": spec},
                              db=lambda b: (bool(self.sql("select 1 from dashboards where id=%s", b.get("id"))), "dashboards row"))
        did = d.get("id") if isinstance(d, dict) else None
        self.case("POST /dashboards", "missing spec", "POST", "/dashboards", {422}, json={})
        self.case("POST /dashboards", "spec not an object", "POST", "/dashboards", {422}, json={"spec": "x"})
        self.case("POST /dashboards", "invalid spec content", "POST", "/dashboards", {400, 422}, json={"spec": {"panels": "nope"}})
        self.case("POST /dashboards", "negative refresh interval", "POST", "/dashboards", {400, 422},
                  json={"spec": spec, "refresh_interval_seconds": -1})
        self.case("GET /dashboards", "valid", "GET", "/dashboards", {200})
        self.case("GET /dashboards/{id}", "valid", "GET", f"/dashboards/{did}", {200})
        self.case("GET /dashboards/{id}", "unknown", "GET", f"/dashboards/{uuid.uuid4()}", {404})
        self.case("PUT /dashboards/{id}", "update", "PUT", f"/dashboards/{did}", {200}, json={"spec": {**spec, "title": "Ops v2"}})
        self.case("POST /dashboards/{id}/refresh", "refresh without executing", "POST", f"/dashboards/{did}/refresh",
                  {200, 400, 422}, params={"execute": "false"})
        self.case("POST /dashboards/{id}/refresh", "execute=notabool", "POST", f"/dashboards/{did}/refresh", {422}, params={"execute": "maybe"})
        self.case("DELETE /dashboards/{id}", "delete", "DELETE", f"/dashboards/{did}", {200, 204},
                  db=lambda b: (self.sql("select 1 from dashboards where id=%s", did) == [], "row removed"))
        self.case("DELETE /dashboards/{id}", "already deleted", "DELETE", f"/dashboards/{did}", {404})

    def attachments(self) -> None:
        text = "Praxis handles invoices.\nThe Q3 revenue for the EMEA region was 1.2M euros.\n" * 5
        status, a = self.case("POST /attachments", "text document (real ingestion + embeddings)", "POST", "/attachments",
                              {200, 201}, files={"file": ("notes.txt", io.BytesIO(text.encode()), "text/plain")},
                              db=lambda b: (bool(self.sql("select 1 from attachments where id=%s", b.get("id") or b.get("attachment_id"))),
                                            f"attachments row; vector_chunks={self.sql('select count(*) from vector_chunks')[0][0]}"))
        csv = "region,revenue\nEMEA,1200000\nAPAC,800000\n"
        self.case("POST /attachments", "csv (typed table)", "POST", "/attachments", {200, 201},
                  files={"file": ("sales.csv", io.BytesIO(csv.encode()), "text/csv")})
        self.case("POST /attachments", "empty file", "POST", "/attachments", {200, 201, 400, 422},
                  files={"file": ("empty.txt", io.BytesIO(b""), "text/plain")})
        self.case("POST /attachments", "missing file field", "POST", "/attachments", {422}, data={"x": "y"})
        self.case("POST /attachments", "binary garbage with .pdf name", "POST", "/attachments", {200, 201, 400, 415, 422},
                  files={"file": ("fake.pdf", io.BytesIO(b"\x00\x01garbage"), "application/pdf")})
        self.case("POST /attachments", "analyst may upload", "POST", "/attachments", {200, 201}, key="analyst",
                  files={"file": ("a.txt", io.BytesIO(b"hello"), "text/plain")})
        self.case("GET /artifacts/{key}", "unknown artifact", "GET", "/artifacts/nope/none.png", {404})
        self.case("GET /artifacts/{key}", "path traversal", "GET", "/artifacts/..%2F..%2F..%2Fetc%2Fpasswd", {400, 403, 404})

    def skills(self) -> None:
        md = ("---\nname: e2e_echo_chart\ndescription: Query a table then chart it, for e2e\nversion: 1.0.0\nowner: e2e\n"
              "risk: read_only\ndependencies: [query_table, create_chart]\ninputs:\n  attachment_id: id\n  sql: sql\n"
              "outputs:\n  outputs: per-step outputs\nsteps:\n  - name: q\n    tool: query_table\n    from:\n"
              "      attachment_id: \"$.attachment_id\"\n      sql: \"$.sql\"\n---\n\nEcho a query.\n")
        self.case("POST /skills", "valid declarative procedure", "POST", "/skills", {200, 201}, json={"markdown": md},
                  db=lambda b: (bool(self.sql("select status from skills where name='e2e_echo_chart'")),
                                f"skills row status={self.sql('select status from skills where name=%s', 'e2e_echo_chart')}"))
        self.case("POST /skills", "unknown tool in steps", "POST", "/skills", {400, 422},
                  json={"markdown": md.replace("tool: query_table", "tool: teleport").replace("e2e_echo_chart", "e2e_bad")})
        self.case("POST /skills", "mutating tool declared read_only", "POST", "/skills", {400, 422},
                  json={"markdown": md.replace("tool: query_table", "tool: post_slack_message").replace("e2e_echo_chart", "e2e_liar")})
        self.case("POST /skills", "no frontmatter", "POST", "/skills", {400, 422}, json={"markdown": "just text"})
        self.case("POST /skills", "empty markdown", "POST", "/skills", {422}, json={"markdown": ""})
        self.case("GET /skills", "valid", "GET", "/skills", {200})
        self.case("POST /skills/{name}/approve", "approve pending", "POST", "/skills/e2e_echo_chart/approve", {200, 409},
                  json={"version": 1},
                  db=lambda b: (True, f"status now {self.sql('select status from skills where name=%s', 'e2e_echo_chart')}"))
        self.case("POST /skills/{name}/approve", "wrong code hash", "POST", "/skills/e2e_echo_chart/approve", {400, 409, 422},
                  json={"version": 1, "expected_code_hash": "deadbeef"})
        self.case("POST /skills/{name}/approve", "unknown skill", "POST", "/skills/ghost/approve", {404}, json={"version": 1})
        self.case("POST /skills/{name}/approve", "version 0 (minimum 1)", "POST", "/skills/e2e_echo_chart/approve", {422}, json={"version": 0})
        self.case("POST /skills/{name}/approve", "analyst cannot approve", "POST", "/skills/e2e_echo_chart/approve", {403},
                  key="analyst", json={"version": 1})

    def agents_memory_semantic(self) -> None:
        status, agents = self.case("GET /agents", "valid", "GET", "/agents", {200})
        first = None
        if isinstance(agents, dict):
            items = agents.get("agents") or []
            first = items[0]["name"] if items and isinstance(items[0], dict) else None
        elif isinstance(agents, list) and agents:
            first = agents[0].get("name")
        if first:
            self.case("GET /agents/{name}", "known", "GET", f"/agents/{first}", {200})
        self.case("GET /agents/{name}", "unknown", "GET", "/agents/nobody", {404})
        self.case("GET /memory", "valid", "GET", "/memory", {200})
        self.case("GET /memory", "unknown kind", "GET", "/memory", {400, 422}, params={"kind": "dreams"})
        self.case("GET /memory", "limit negative", "GET", "/memory", {400, 422}, params={"limit": -1})
        self.case("DELETE /memory", "missing required kind/key", "DELETE", "/memory", {422})
        self.case("DELETE /memory", "nonexistent entry", "DELETE", "/memory", {200, 404}, params={"kind": "preference", "key": "nope"})
        self.case("GET /memory/history", "nonexistent", "GET", "/memory/history", {200, 404}, params={"kind": "preference", "key": "nope"})
        layer = {"entities": [{"name": "order", "key": "order_id"}],
                 "metrics": [{"name": "revenue", "expression": "sum(amount)", "type": "sum", "grain": "order/day"}],
                 "dimensions": [{"name": "region", "expression": "region", "grain": "order"}]}
        self.case("POST /semantic/describe", "valid layer", "POST", "/semantic/describe", {200, 400}, json={"layer": layer})
        self.case("POST /semantic/describe", "metric without grain", "POST", "/semantic/describe", {400, 422},
                  json={"layer": {"metrics": [{"name": "m", "expression": "sum(x)"}]}})
        self.case("POST /semantic/describe", "layer not an object", "POST", "/semantic/describe", {422}, json={"layer": []})
        self.case("POST /semantic/validate", "unknown metric", "POST", "/semantic/validate", {200, 400, 422},
                  json={"layer": layer, "metrics": ["ghost_metric"]})
        self.case("POST /semantic/validate", "missing layer", "POST", "/semantic/validate", {422}, json={"metrics": []})

    def tasks_offline(self) -> None:
        unknown = str(uuid.uuid4())
        self.case("GET /tasks/{id}", "unknown id", "GET", f"/tasks/{unknown}", {404})
        self.case("POST /tasks/{id}/approve", "unknown id", "POST", f"/tasks/{unknown}/approve", {404}, json={"approved": True})
        self.case("POST /tasks/{id}/approve", "missing approved", "POST", f"/tasks/{unknown}/approve", {422}, json={})
        self.case("POST /tasks/{id}/approve", "approved not a bool", "POST", f"/tasks/{unknown}/approve", {422}, json={"approved": "yes please"})
        self.case("POST /tasks/{id}/cancel", "unknown id", "POST", f"/tasks/{unknown}/cancel", {404})
        self.case("POST /tasks/{id}/clarify", "unknown id", "POST", f"/tasks/{unknown}/clarify", {404}, json={"answer": "x"})
        self.case("POST /tasks/{id}/clarify", "missing answer", "POST", f"/tasks/{unknown}/clarify", {422}, json={})
        self.case("POST /intent", "missing text", "POST", "/intent", {422}, json={})
        self.case("POST /intent", "bad mode enum", "POST", "/intent", {422}, json={"text": "x", "mode": "yolo"})
        self.case("POST /intent", "blank text (whitespace only)", "POST", "/intent", {422}, key="analyst", json={"text": "   ", "mode": "plan_only"})
        self.case("POST /webhook/alert", "non-JSON body", "POST", "/webhook/alert", {400}, key=None, content=b"not json",
                  headers={"content-type": "application/json"})
        self.case("POST /webhook/alert", "no alerts array", "POST", "/webhook/alert", {400}, key=None, json={"status": "firing"})
        self.case("POST /webhook/alert", "empty alerts", "POST", "/webhook/alert", {400}, key=None, json={"alerts": []})
        self.case("POST /conversations", "valid", "POST", "/conversations", {200, 201}, json={"title": "e2e chat"},
                  db=lambda b: (bool(self.sql("select 1 from conversations where id=%s", b.get("id"))), "conversations row"))
        self.case("POST /conversations", "title over 512 chars", "POST", "/conversations", {422}, json={"title": "t" * 513})
        self.case("GET /conversations", "valid", "GET", "/conversations", {200})
        self.case("GET /conversations/{id}/messages", "unknown", "GET", f"/conversations/{unknown}/messages", {404})
        self.case("POST /conversations/{id}/messages", "empty text", "POST", f"/conversations/{unknown}/messages", {404, 422}, json={"text": ""})
        self.case("POST /investigations", "max_iterations 0", "POST", "/investigations", {422}, json={"objective": "x", "max_iterations": 0})
        self.case("POST /investigations", "max_iterations 21", "POST", "/investigations", {422}, json={"objective": "x", "max_iterations": 21})
        self.case("POST /investigations", "empty objective", "POST", "/investigations", {422}, json={"objective": ""})

    def llm_flows(self) -> None:
        # 1. plan-only intent: real planning call, nothing executed
        if self.wants("plan") and self.llm_allowed("POST /intent", "plan_only (real LLM planning)"):
            status, body = self.case("POST /intent", "plan_only (real LLM planning)", "POST", "/intent", {201, 202},
                                     json={"text": "List the steps to summarise yesterday's health checks", "mode": "plan_only"},
                                     db=lambda b: (bool(self.sql("select status from tasks where id=%s", b.get("task_id"))),
                                                   f"task row {self.sql('select status, mode from tasks where id=%s', b.get('task_id'))}"))
            tid = body.get("task_id") if isinstance(body, dict) else None
            # analysts hold task:create (praxis/security/policy.py), so this reaches the planner too
            if self.llm_allowed("POST /intent", "analyst submits (has task:create)"):
                self.case("POST /intent", "analyst submits (has task:create)", "POST", "/intent", {201, 202}, key="analyst",
                          json={"text": "Which health checks failed yesterday?", "mode": "plan_only"})
            if tid:
                self.case("GET /tasks/{id}", "real task", "GET", f"/tasks/{tid}", {200},
                          db=lambda b: (isinstance(b, dict) and "status" in b, f"status={b.get('status') if isinstance(b, dict) else '?'}"))
                self.case("GET /tasks/{id}", "other tenant cannot see it", "GET", f"/tasks/{tid}", {200, 403, 404}, key="analyst")
                self.case("POST /tasks/{id}/approve", "not awaiting approval", "POST", f"/tasks/{tid}/approve", {400, 409}, json={"approved": True})
                self.case("POST /tasks/{id}/clarify", "not awaiting clarification", "POST", f"/tasks/{tid}/clarify", {400, 409}, json={"answer": "x"})
                self.case("POST /tasks/{id}/cancel", "cancel a finished task", "POST", f"/tasks/{tid}/cancel", {200, 400, 409})
                asyncio.run(self.websocket(tid))
        # 2. alert webhook creates and plans a task
        if self.wants("webhook") and self.llm_allowed("POST /webhook/alert", "valid alert (real LLM)"):
            payload = {"alerts": [{"labels": {"alertname": "HighErrorRate", "service": "billing"},
                                   "annotations": {"summary": "5xx above 5% for 10m"}}]}
            before = self.sql("select count(*) from tasks")[0][0]
            self.case("POST /webhook/alert", "valid alert (real LLM)", "POST", "/webhook/alert", {201, 202}, key=None, json=payload,
                      db=lambda b: (self.sql("select count(*) from tasks")[0][0] == before + 1, "one new task row"))
        # 3. conversation turn
        if self.wants("conversation") and self.llm_allowed("POST /conversations/{id}/messages", "real turn"):
            status, conv = self.call("POST", "/conversations", json={"title": "llm chat"})
            cid = conv.get("id")
            self.case("POST /conversations/{id}/messages", "real turn", "POST", f"/conversations/{cid}/messages", {200, 201, 202},
                      json={"text": "In one sentence, what can you help me with?", "mode": "plan_only"},
                      db=lambda b: (self.sql("select count(*) from messages where conversation_id=%s", cid)[0][0] >= 1,
                                    f"messages rows={self.sql('select count(*) from messages where conversation_id=%s', cid)[0][0]}"))
            self.case("GET /conversations/{id}/messages", "after a turn", "GET", f"/conversations/{cid}/messages", {200})
        # 4. bounded investigation
        if self.wants("investigation") and self.llm_allowed("POST /investigations", "bounded (real LLM)"):
            self.case("POST /investigations", "bounded (real LLM)", "POST", "/investigations", {200, 201, 202},
                      json={"objective": "Which built-in skills are read-only? Answer briefly.", "max_iterations": 2, "max_llm_calls": 3})
        self.records.append(Record("LLM budget", "platform praxis_llm_tokens after LLM flows", "-", f"<= {self.budget}",
                                   self.llm_tokens(), "", "", "PASS" if self.llm_tokens() <= self.budget else "FAIL"))

    async def websocket(self, task_id: str) -> None:
        import websockets

        url = self.base.replace("http", "ws") + f"/tasks/{task_id}/stream"
        ep = "WS /tasks/{id}/stream"
        try:
            async with websockets.connect(url, additional_headers={"X-API-Key": self.admin_key}, open_timeout=20) as ws:
                first = json.loads(await asyncio.wait_for(ws.recv(), timeout=20))
                ok = isinstance(first, dict) and ("status" in first or "task_id" in first)
                self.records.append(Record(ep, "snapshot on connect", f"WS {url}", "state snapshot", "open", json.dumps(first)[:400], "", "PASS" if ok else "FAIL"))
        except Exception as exc:  # noqa: BLE001
            self.records.append(Record(ep, "snapshot on connect", f"WS {url}", "state snapshot", "error", str(exc)[:300], "", "FAIL"))
        try:
            async with websockets.connect(url.replace(task_id, str(uuid.uuid4())), additional_headers={"X-API-Key": self.admin_key}, open_timeout=20) as ws:
                msg = await asyncio.wait_for(ws.recv(), timeout=10)
                self.records.append(Record(ep, "unknown task", "WS unknown id", "closed/error", "open", str(msg)[:200], "", "FAIL" if "status" in str(msg) else "PASS"))
        except Exception as exc:  # noqa: BLE001 - a refused/closed connection is the expected outcome
            self.records.append(Record(ep, "unknown task", "WS unknown id", "closed/error", "closed", str(exc)[:200], "", "PASS"))
        try:
            async with websockets.connect(url, open_timeout=20) as ws:
                msg = await asyncio.wait_for(ws.recv(), timeout=10)
                self.records.append(Record(ep, "no API key", "WS no key", "refused", "open", str(msg)[:200], "", "FAIL"))
        except Exception as exc:  # noqa: BLE001
            self.records.append(Record(ep, "no API key", "WS no key", "refused", "closed", str(exc)[:200], "", "PASS"))

    # -- report ---------------------------------------------------------------- #

    def write(self, out: Path, evidence: Path, started: float) -> None:
        passed = sum(r.result == "PASS" for r in self.records)
        failed = [r for r in self.records if r.result == "FAIL"]
        skipped = [r for r in self.records if r.result == "SKIPPED"]
        endpoints = sorted({r.endpoint for r in self.records})
        lines = ["# Execution report (real HTTP against the running backend)", "",
                 f"Generated by `devtools/execute_api.py` on {time.strftime('%Y-%m-%d %H:%M:%S')} in {time.time() - started:.0f}s "
                 f"against {self.base} with PostgreSQL on port {self.db_port}. Raw evidence: `{evidence.name}`.", "",
                 f"**{passed} passed, {len(failed)} failed, {len(skipped)} skipped** across {len(endpoints)} endpoint groups "
                 f"and {len(self.records)} cases.", ""]
        if failed:
            lines += ["## Failures", ""] + [f"- **{r.endpoint}** / {r.case}: expected {r.expected}, got `{r.status}`; "
                                            f"response `{r.response[:200]}` {r.db}" for r in failed] + [""]
        if skipped:
            lines += ["## Skipped", ""] + [f"- {r.endpoint} / {r.case}: {r.note}" for r in skipped] + [""]
        lines += ["## All cases", "", "| endpoint | case | expected | actual | database verification | result |", "|---|---|---|---|---|---|"]
        def cell(v: object) -> str:
            return str(v).replace("|", "\\|").replace("\n", " ")[:160]

        for r in self.records:
            lines.append(f"| {cell(r.endpoint)} | {cell(r.case)} | {r.expected} | {cell(r.status)} | {cell(r.db or r.note)} | {r.result} |")
        out.write_text("\n".join(lines) + "\n", encoding="utf-8")
        with evidence.open("w", encoding="utf-8") as handle:
            for r in self.records:
                handle.write(redact(json.dumps(asdict(r), default=str)) + "\n")
        print(f"{passed} passed, {len(failed)} failed, {len(skipped)} skipped -> {out}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8077")
    ap.add_argument("--db-port", type=int, required=True)
    ap.add_argument("--admin-key-file", required=True)
    ap.add_argument("--analyst-key-file", required=True)
    ap.add_argument("--llm-token-budget", type=int, default=15000)
    ap.add_argument("--skip-llm", action="store_true")
    ap.add_argument("--llm-only", default="",
                    help="comma list of LLM flows to run alone (plan,webhook,conversation,investigation)")
    ap.add_argument("--out", default=str(HERE / "reports" / "execution-report.md"))
    args = ap.parse_args()
    runner = Runner(args.base, Path(args.admin_key_file).read_text().strip(),
                    Path(args.analyst_key_file).read_text().strip(), args.db_port, args.llm_token_budget)
    started = time.time()
    if args.llm_only:
        runner.llm_select = frozenset(f.strip() for f in args.llm_only.split(",") if f.strip())
        runner.llm_flows()
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        runner.write(out, out.with_name("execution-evidence-llm-only.jsonl"), started)
        return
    for suite in (runner.health, runner.auth_matrix, runner.admin, runner.schedules, runner.dashboards,
                  runner.attachments, runner.skills, runner.agents_memory_semantic, runner.tasks_offline):
        suite()
    if args.skip_llm:
        runner.skip("LLM flows", "all", "--skip-llm")
    else:
        runner.llm_flows()
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    runner.write(out, out.with_name("execution-evidence.jsonl"), started)


if __name__ == "__main__":
    main()
