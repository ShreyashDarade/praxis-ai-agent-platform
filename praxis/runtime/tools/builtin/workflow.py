"""workflow: run a Python script that orchestrates several subagents.

A workflow is `async def run(wf, args)` (inline `script`, or `.praxis/workflows/<name>.py`):

    async def run(wf, args):
        wf.phase("Review")
        reports = await wf.parallel([wf.agent(f"Review {f}", label=f) for f in args["files"]])
        wf.phase("Verify")
        return await wf.agent("Verify these findings: " + "\\n".join(reports))

`wf.agent(prompt, **opts)` runs a subagent and returns its report; `wf.parallel(coros)`
runs them together; `wf.pipeline(items, *stages)` streams each item through the stages;
`wf.log(text)` notes progress. Every agent() result is cached per run, so
`resume_from_run_id` replays finished calls and only reruns from the first change.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
import uuid
from pathlib import Path
from typing import Any

from praxis.runtime.kernel.types import ToolOutput
from praxis.runtime.tools.base import Category, Tool, ToolContext, register_tool

MAX_AGENTS = 24


class Workflow:
    def __init__(self, ctx: ToolContext, run_id: str, cache: dict[str, Any], max_parallel: int):
        self.ctx = ctx
        self.run_id = run_id
        self.cache = cache
        self.calls = 0
        self.logs: list[str] = []
        self.phases: list[str] = []
        self.sem = asyncio.Semaphore(max_parallel)
        self._emit = ctx.services.get("emit")

    def _event(self, kind: str, **data: Any) -> None:
        if self._emit:
            self._emit(kind, run_id=self.run_id, **data)

    def phase(self, title: str) -> None:
        self.phases.append(title)
        self._event("workflow_phase", title=title)

    def log(self, text: str) -> None:
        self.logs.append(str(text))
        self._event("workflow_log", text=str(text)[:500])

    async def agent(self, prompt: str, *, label: str | None = None, **options: Any) -> str:
        index = self.calls
        self.calls += 1
        if self.calls > MAX_AGENTS:
            raise RuntimeError(f"a workflow may start at most {MAX_AGENTS} agents")
        key = (
            f"{index}:"
            + hashlib.sha256(
                json.dumps([prompt, options], sort_keys=True, default=str).encode()
            ).hexdigest()[:16]
        )
        if key in self.cache:
            self._event("workflow_agent", label=label or f"agent {index}", cached=True)
            return self.cache[key]
        spawn = self.ctx.services.get("spawn_subagent")
        if spawn is None:
            raise RuntimeError("subagents are not available in this session")
        async with self.sem:
            self._event("workflow_agent", label=label or f"agent {index}", cached=False)
            result = await spawn(
                label or f"workflow step {index}",
                prompt,
                options.pop("read_only", None),
                **{
                    k: v for k, v in options.items() if k in ("subagent_type", "model", "isolation")
                },
            )
        if result.get("error"):
            raise RuntimeError(f"agent {label or index} failed: {result['error']}")
        report = result.get("report") or ""
        self.cache[key] = report
        return report

    async def parallel(self, coros: list) -> list:
        return list(await asyncio.gather(*coros))

    async def pipeline(self, items: list, *stages) -> list:
        async def through(item):
            value = item
            for stage in stages:
                value = await stage(item, value)
            return value

        return await self.parallel([through(i) for i in items])


def _runs_dir(ctx: ToolContext) -> Path:
    base = Path(ctx.services.get("session_dir") or ctx.scratch_dir)
    path = base / "workflows"
    path.mkdir(parents=True, exist_ok=True)
    return path


@register_tool
class WorkflowTool(Tool):
    name = "workflow"
    category = Category.EXEC
    description = (
        "Run a multi-agent workflow script: `async def run(wf, args)` using wf.agent(prompt), "
        "wf.parallel([...]), wf.pipeline(items, *stages), wf.phase(title), wf.log(text). Pass "
        "`script` inline or `name` of .praxis/workflows/<name>.py. resume_from_run_id reuses "
        "finished agent() results of an earlier run. Returns run()'s return value."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "script": {"type": "string"},
            "name": {"type": "string"},
            "args": {"type": "object"},
            "resume_from_run_id": {"type": "string"},
            "max_parallel": {"type": "integer", "description": "default 4"},
        },
    }

    def match_target(self, args: dict[str, Any]) -> str:
        return str(args.get("name") or "inline")

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
        source = args.get("script")
        if not source and args.get("name"):
            path = ctx.cwd / ".praxis" / "workflows" / f"{args['name']}.py"
            if not path.is_file():
                return ToolOutput(f"no workflow file {path}", is_error=True)
            source = path.read_text(encoding="utf-8")
        if not source:
            return ToolOutput("give a script or a workflow name", is_error=True)
        runs = _runs_dir(ctx)
        cache: dict[str, Any] = {}
        resume = args.get("resume_from_run_id")
        if resume:
            try:
                cache = json.loads((runs / f"{resume}.json").read_text(encoding="utf-8"))["cache"]
            except (OSError, ValueError, KeyError):
                return ToolOutput(f"no saved run '{resume}'", is_error=True)
        run_id = "wf_" + uuid.uuid4().hex[:8]
        namespace: dict[str, Any] = {"__name__": f"praxis_workflow_{run_id}"}
        try:
            exec(compile(source, f"<workflow {args.get('name') or 'inline'}>", "exec"), namespace)
        except SyntaxError as exc:
            return ToolOutput(f"the workflow script does not compile: {exc}", is_error=True)
        entry = namespace.get("run")
        if not asyncio.iscoroutinefunction(entry):
            return ToolOutput("the script must define `async def run(wf, args)`", is_error=True)
        wf = Workflow(ctx, run_id, cache, max(1, min(int(args.get("max_parallel") or 4), 8)))
        wf._event("workflow_start", name=args.get("name") or "inline")
        started = time.time()
        error = None
        try:
            result = await entry(wf, args.get("args") or {})
        except Exception as exc:  # noqa: BLE001 - the run is saved so it can be resumed
            result, error = None, f"{type(exc).__name__}: {exc}"
        record = {
            "run_id": run_id,
            "resumed_from": resume,
            "cache": wf.cache,
            "phases": wf.phases,
            "logs": wf.logs,
            "agents": wf.calls,
            "error": error,
            "seconds": round(time.time() - started, 1),
        }
        (runs / f"{run_id}.json").write_text(
            json.dumps(record, default=str, indent=1), encoding="utf-8"
        )
        wf._event("workflow_end", status="failed" if error else "completed", agents=wf.calls)
        if error:
            return ToolOutput(
                f"workflow {run_id} failed: {error}\nResume with resume_from_run_id={run_id} "
                "after fixing the script.",
                is_error=True,
                metadata={"run_id": run_id},
            )
        text = result if isinstance(result, str) else json.dumps(result, default=str, indent=1)
        return ToolOutput(
            f"[workflow {run_id}: {wf.calls} agent(s), phases: {', '.join(wf.phases) or '-'}]\n"
            f"{text}",
            metadata={"run_id": run_id, "agents": wf.calls},
        )
