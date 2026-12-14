"""Reverse-traces every API of the running Praxis application (Phase 13).

For each route: middleware -> auth/permission -> request validation (parameters and
constraints from the OpenAPI schema) -> handler -> services (AST call graph, resolved
through module globals and the container's typed getters) -> database operations per
table -> external integrations -> response. Then reverse indexes: table -> callers,
service -> callers, background job -> tables, and feature <-> API matrices.

Run:  PRAXIS_DATABASE_URL=... python devtools/trace_api.py [reports/api-traceability.md]

Static analysis has limits, stated in the report: calls through dynamic dispatch
(skill.run on a registry lookup, connector methods resolved at run time) are reported
at the dispatch point, not followed into every implementation.
"""
from __future__ import annotations

import ast
import inspect
import sys
import textwrap
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.routing import APIRoute, APIWebSocketRoute  # noqa: E402
from starlette.routing import Mount  # noqa: E402

from praxis.api import container  # noqa: E402
from praxis.api.main import app  # noqa: E402
from praxis.persistence.models import Base  # noqa: E402

MODELS = {m.class_.__name__: m.class_.__tablename__ for m in Base.registry.mappers}
MODEL_CLASSES = {m.class_: m.class_.__tablename__ for m in Base.registry.mappers}  # by identity: aliases work
EXTERNAL = {
    "praxis.llm": "LLM provider (Anthropic/OpenAI)",
    "praxis.connectors": "external connector (SQL/REST/GraphQL/Slack/GitHub/Prometheus/S3/Mongo/Neo4j/ES/MCP/web)",
    "praxis.sandbox": "Docker sandbox",
    "praxis.ingestion": "ingestion pipeline (parsers, OCR, embeddings)",
    "praxis.persistence.blob_store": "blob store (local filesystem)",
    "praxis.persistence.s3_blob_store": "blob store (S3)",
    "praxis.analytics": "analytics/visualisation (plotly, duckdb)",
    "praxis.cache": "cache (memory/Redis)",
}
FEATURES = [
    ("/intent", "Task orchestration"), ("/tasks", "Task orchestration"), ("/webhook", "Alert-driven tasks"),
    ("/attachments", "Ingestion & retrieval"), ("/artifacts", "Ingestion & retrieval"),
    ("/admin", "Identity, RBAC & audit"), ("/dashboards", "Analytics & dashboards"),
    ("/schedules", "Scheduling"), ("/conversations", "Conversations"), ("/skills", "Capabilities (skills)"),
    ("/agents", "Specialist agents"), ("/memory", "Typed memory"), ("/semantic", "Semantic layer"),
    ("/investigations", "Investigations (agentic loop)"), ("/health", "Health & observability"),
    ("/livez", "Health & observability"), ("/readyz", "Health & observability"), ("/metrics", "Health & observability"),
    ("/code", "Engineering runtime (mounted)"),
]
TABLES = set(MODELS.values())
SQL_TABLE = __import__("re").compile(r"\b(FROM|INSERT INTO|UPDATE|DELETE FROM)\s+([a-z_]+)", 2)
MUTATING_ATTRS = {"add", "add_all", "delete", "merge", "commit", "flush", "execute"}


def feature(path: str) -> str:
    return next((f for prefix, f in FEATURES if path.startswith(prefix)), "Other")


class Tracer:
    def __init__(self, max_depth: int = 5) -> None:
        self.max_depth = max_depth
        self.seen: dict[str, dict] = {}

    def trace(self, fn, depth: int = 0) -> dict:
        key = f"{getattr(fn, '__module__', '?')}.{getattr(fn, '__qualname__', repr(fn))}"
        if key in self.seen:
            return self.seen[key]
        info = {"calls": set(), "tables": defaultdict(set), "external": set(), "dynamic": set()}
        self.seen[key] = info
        try:
            source = textwrap.dedent(inspect.getsource(fn))
            tree = ast.parse(source)
        except (OSError, TypeError, SyntaxError):
            return info
        glb = getattr(fn, "__globals__", {})
        instance_types: dict[str, type] = {}
        qual = getattr(fn, "__qualname__", "")
        owner = glb.get(qual.split(".")[0]) if "." in qual else None
        if isinstance(owner, type):
            instance_types["self"] = owner  # self.method -> resolved through the class (and its MRO)
        for node in ast.walk(tree):
            # x = container.get_orchestrator()  ->  x is an Orchestrator (from the getter's annotation)
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
                target = self._resolve(node.value.func, glb, {})
                cls = self._returns(target)
                for t in node.targets:
                    if isinstance(t, ast.Name) and cls is not None:
                        instance_types[t.id] = cls
            if isinstance(node, ast.Name) and isinstance(glb.get(node.id), type) and glb[node.id] in MODEL_CLASSES:
                info["tables"][MODEL_CLASSES[glb[node.id]]].add("read")
            if isinstance(node, ast.Call):
                self._call(node, glb, instance_types, info, depth)
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                # raw SQL (e.g. the task queue's SKIP LOCKED statements)
                for match in SQL_TABLE.finditer(node.value):
                    verb, table = match.group(1).upper(), match.group(2)
                    if table in TABLES:
                        info["tables"][table].add({"SELECT": "read", "FROM": "read", "INSERT": "insert",
                                                   "UPDATE": "update", "DELETE": "delete"}.get(verb.split()[0], "read"))
        return info

    def _call(self, node: ast.Call, glb, instance_types, info, depth) -> None:
        func = node.func

        def table_of(name):
            obj = glb.get(name)
            return MODEL_CLASSES.get(obj) if isinstance(obj, type) else None
        # ORM operations
        if isinstance(func, ast.Attribute) and func.attr in MUTATING_ATTRS:
            for arg in node.args:
                name = arg.id if isinstance(arg, ast.Name) else None
                if isinstance(arg, ast.Call) and isinstance(arg.func, ast.Name):
                    name = arg.func.id
                if name and table_of(name):
                    info["tables"][table_of(name)].add("delete" if func.attr == "delete" else "write")
        if isinstance(func, ast.Name) and table_of(func.id):
            info["tables"][table_of(func.id)].add("insert")
        if isinstance(func, ast.Name) and func.id in ("select", "update", "delete", "insert"):
            for arg in node.args:
                if isinstance(arg, ast.Name) and table_of(arg.id):
                    op = {"select": "read", "update": "update", "delete": "delete", "insert": "insert"}[func.id]
                    info["tables"][table_of(arg.id)].add(op)
        target = self._resolve(func, glb, instance_types)
        if target is None:
            if isinstance(func, ast.Attribute) and func.attr in ("run", "query", "write", "read_page", "complete"):
                info["dynamic"].add(f".{func.attr}() (resolved at run time)")
            return
        module = getattr(target, "__module__", "") or ""
        for prefix, label in EXTERNAL.items():
            if module.startswith(prefix):
                info["external"].add(label)
        if module.startswith("praxis."):
            name = f"{module}.{getattr(target, '__qualname__', '')}"
            info["calls"].add(name)
            if depth < self.max_depth:
                sub = self.trace(target, depth + 1)
                info["calls"] |= sub["calls"]
                info["external"] |= sub["external"]
                info["dynamic"] |= sub["dynamic"]
                for table, ops in sub["tables"].items():
                    info["tables"][table] |= ops

    @staticmethod
    def _returns(fn):
        if fn is None:
            return None
        ann = getattr(fn, "__annotations__", {}).get("return")
        if isinstance(ann, str):
            name = ann.split("|")[0].strip()
            ann = getattr(fn, "__globals__", {}).get(name)
            if ann is None:  # imported inside the function: find the class among loaded modules
                for mod_name, module in list(sys.modules.items()):
                    if mod_name.startswith("praxis.") and isinstance(getattr(module, name, None), type):
                        ann = getattr(module, name)
                        break
        return ann if isinstance(ann, type) else None

    @staticmethod
    def _resolve(func, glb, instance_types):
        try:
            if isinstance(func, ast.Name):
                obj = glb.get(func.id)
                return obj.__init__ if isinstance(obj, type) and obj.__module__.startswith("praxis") else obj
            if isinstance(func, ast.Attribute):
                base = func.value
                if isinstance(base, ast.Name):
                    if base.id in instance_types:
                        return getattr(instance_types[base.id], func.attr, None)
                    if base.id == "self":
                        return None
                    holder = glb.get(base.id)
                    return getattr(holder, func.attr, None) if holder is not None else None
                if isinstance(base, ast.Call):  # container.get_orchestrator().start_task(...)
                    cls = Tracer._returns(Tracer._resolve(base.func, glb, instance_types))
                    return getattr(cls, func.attr, None) if cls else None
        except Exception:  # noqa: BLE001 - best effort
            return None
        return None


def permissions_of(route: APIRoute) -> list[str]:
    found = []
    def walk(dep):
        call = dep.call
        for cell in getattr(call, "__closure__", None) or ():
            value = cell.cell_contents
            if type(value).__name__ == "Permission":
                found.append(value.value)
        for sub in dep.dependencies:
            walk(sub)
    walk(route.dependant)
    return sorted(set(found))


def params_of(route: APIRoute, spec: dict) -> list[str]:
    op = spec["paths"].get(route.path_format, {}).get(sorted(route.methods)[0].lower(), {})
    out = []
    for p in op.get("parameters", []):
        sch = p.get("schema", {})
        cons = {k: sch[k] for k in ("minimum", "maximum", "minLength", "maxLength", "enum", "default") if k in sch}
        out.append(f"{p['in']}:`{p['name']}` {sch.get('type', sch.get('anyOf', '?'))}{' required' if p.get('required') else ''}{' ' + str(cons) if cons else ''}")
    body = op.get("requestBody", {}).get("content", {})
    for ctype, content in body.items():
        ref = content.get("schema", {}).get("$ref", "")
        schema = spec["components"]["schemas"].get(ref.split("/")[-1], content.get("schema", {}))
        required = set(schema.get("required", []))
        for name, prop in schema.get("properties", {}).items():
            cons = {k: prop[k] for k in ("minLength", "maxLength", "minimum", "maximum", "enum", "default", "pattern") if k in prop}
            kind = prop.get("type") or "|".join(str(a.get("type", a.get("$ref", "?").split("/")[-1])) for a in prop.get("anyOf", [])) or prop.get("$ref", "?").split("/")[-1]
            out.append(f"body({ctype.split('/')[-1]}):`{name}` {kind}{' required' if name in required else ''}{' ' + str(cons) if cons else ''}")
    return out


def walk_routes(routes):
    """Flattens routes, including FastAPI's lazily-included routers (fastapi >= 0.16x)."""
    for route in routes:
        inner = getattr(route, "original_router", None)
        if inner is not None:
            yield from walk_routes(inner.routes)
        else:
            yield route


def main() -> None:
    spec = app.openapi()
    tracer = Tracer()
    middleware = [m.cls.__name__ for m in app.user_middleware] or ["(none beyond FastAPI defaults)"]
    rows = []
    for route in walk_routes(app.routes):
        if isinstance(route, APIRoute):
            for method in sorted(route.methods):
                info = tracer.trace(route.endpoint)
                rows.append((method, route.path, route, info))
        elif isinstance(route, APIWebSocketRoute):
            rows.append(("WS", route.path, route, tracer.trace(route.endpoint)))
        elif isinstance(route, Mount):
            rows.append(("MOUNT", route.path, route, None))
    table_callers, service_callers = defaultdict(set), defaultdict(set)
    out = ["# API traceability report", "",
           "Generated from the running application by `devtools/trace_api.py`; regenerate after changes.", "",
           f"Global middleware: {', '.join(middleware)}. Authentication: `praxis.api.dependencies.current_principal` "
           "(X-API-Key or Bearer -> `api_keys` lookup) when `auth_enabled`; permission checks via `require(...)` "
           "write an `audit_log` row either way.", "",
           "Limits: dispatch through registries (a skill's `run`, a connector resolved by name) is reported at the "
           "dispatch point. The WebSocket and mounted `/code` app are listed; `/code` is traced in praxis/runtime/README.md.", ""]
    out += ["## Endpoints", ""]
    for method, path, route, info in sorted(rows, key=lambda r: (r[1], r[0])):
        out.append(f"### {method} {path}")
        out.append(f"- Feature: {feature(path)}")
        if method == "MOUNT":
            out.append("- Sub-application: praxis.runtime HTTP API (sessions, messages, tools, files, IDE); gated by `code:execute`.")
            out.append("")
            continue
        perms = permissions_of(route) if isinstance(route, APIRoute) else []
        out.append(f"- Auth: {('require ' + ', '.join(perms)) if perms else 'none (public)'}")
        params = params_of(route, spec) if isinstance(route, APIRoute) else ["websocket: task_id path, server-pushed events"]
        out.append("- Parameters: " + ("; ".join(params) if params else "none"))
        handler = f"{route.endpoint.__module__}.{route.endpoint.__qualname__}"
        services = sorted(c for c in info["calls"] if not c.startswith("praxis.persistence.models"))
        out.append(f"- Chain: request -> middleware -> auth -> validation -> `{handler}`"
                   + (" -> " + " -> ".join(f"`{s.split('.', 1)[1]}`" for s in services[:12]) if services else ""))
        if len(services) > 12:
            out.append(f"  - ... and {len(services) - 12} more services: " + ", ".join(f"`{s.split('.', 1)[1]}`" for s in services[12:40]))
        tables = {t: sorted(ops) for t, ops in sorted(info["tables"].items())}
        out.append("- Database: " + (", ".join(f"`{t}` ({'/'.join(o)})" for t, o in tables.items()) or "none"))
        out.append("- External: " + (", ".join(sorted(info["external"])) or "none") + (
            f"; dynamic dispatch: {', '.join(sorted(info['dynamic']))}" if info["dynamic"] else ""))
        if isinstance(route, APIRoute):
            model = getattr(route.response_model, "__name__", None)
            out.append(f"- Response: HTTP {route.status_code or 200}" + (f", model `{model}`" if model else ", JSON"))
        else:
            out.append("- Response: WebSocket messages (task state snapshots)")
        out.append("")
        for t in tables:
            table_callers[t].add(f"{method} {path}")
        for s in services:
            service_callers[s].add(f"{method} {path}")
    # background jobs
    out += ["## Background jobs (reverse trace)", ""]
    jobs = []
    if container.scheduler is not None:
        for name in ("record_health_scan", "sweep_stale_approvals", "run_due_schedules"):
            fn = getattr(container, name, None)
            if fn:
                jobs.append((name, tracer.trace(fn)))
    for name, info in jobs:
        tables = ", ".join(f"`{t}` ({'/'.join(sorted(o))})" for t, o in sorted(info["tables"].items())) or "none"
        out.append(f"- `{name}` (scheduler job): database {tables}; external {', '.join(sorted(info['external'])) or 'none'}")
        for t in info["tables"]:
            table_callers[t].add(f"job {name}")
    out += ["", "## Table -> callers", ""]
    for t in sorted(set(MODELS.values())):
        callers = sorted(table_callers.get(t, []))
        out.append(f"- `{t}`: " + (", ".join(callers) if callers else "not resolved statically: reached through objects held at run time (checkpointer, vector/graph store, memory store, dead-letter queue); see reports/execution-report.md for the observed writes"))
    out += ["", "## Feature -> API", ""]
    by_feature = defaultdict(list)
    for method, path, *_ in rows:
        by_feature[feature(path)].append(f"{method} {path}")
    for f in sorted(by_feature):
        out.append(f"- **{f}**: " + ", ".join(sorted(by_feature[f])))
    out += ["", "## Most-used services (service -> number of APIs that reach it)", ""]
    for s, callers in sorted(service_callers.items(), key=lambda kv: -len(kv[1]))[:25]:
        out.append(f"- `{s.split('.', 1)[1]}`: {len(callers)} APIs")
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("reports/api-traceability.md")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("\n".join(out) + "\n", encoding="utf-8")
    print(f"wrote {target} ({len(rows)} routes)")


if __name__ == "__main__":
    main()
