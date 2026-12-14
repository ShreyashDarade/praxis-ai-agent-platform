"""Bridge to the Praxis platform API: hand data-and-operations work to the platform's
orchestrator (planning, connectors, approvals) from an engineering session."""

from __future__ import annotations

import os
from typing import Any

import httpx

from praxis.runtime.kernel.types import ToolOutput
from praxis.runtime.tools.base import Category, Tool, ToolContext, register_tool


@register_tool
class PraxisPlatform(Tool):
    name = "praxis_platform"
    category = Category.NETWORK
    description = (
        "Use the Praxis platform: submit(intent, mode) runs a data/operations task through its "
        "orchestrator and connectors; status(task_id) reads a task; approve(task_id, approved) "
        "answers a pending approval; skills() lists platform capabilities."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "action": {"type": "string"},
            "intent": {"type": "string"},
            "mode": {
                "type": "string",
                "description": "execute (default) | plan | dry_run | read_only",
            },
            "task_id": {"type": "string"},
            "approved": {"type": "boolean"},
        },
        "required": ["action"],
    }

    def match_target(self, args: dict[str, Any]) -> str:
        return str(args.get("action", ""))

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
        cfg = ctx.settings.platform
        if not cfg.base_url:
            return ToolOutput("platform.base_url is not configured", is_error=True)
        key = os.environ.get(cfg.api_key_env)
        headers = {"X-API-Key": key} if key else {}
        action = args["action"]
        try:
            async with httpx.AsyncClient(
                base_url=cfg.base_url.rstrip("/"), headers=headers, timeout=cfg.timeout_seconds
            ) as http:
                if action == "submit":
                    if not str(args.get("intent", "")).strip():
                        return ToolOutput("submit needs an intent", is_error=True)
                    response = await http.post(
                        "/intent",
                        json={"text": args["intent"], "mode": args.get("mode", "execute")},
                    )
                elif action == "status":
                    response = await http.get(f"/tasks/{args.get('task_id', '')}")
                elif action == "approve":
                    response = await http.post(
                        f"/tasks/{args.get('task_id', '')}/approve",
                        json={"approved": bool(args.get("approved"))},
                    )
                elif action == "skills":
                    response = await http.get("/skills")
                else:
                    return ToolOutput(f"unknown action '{action}'", is_error=True)
        except httpx.HTTPError as exc:
            return ToolOutput(
                f"could not reach the platform at {cfg.base_url}: {exc}", is_error=True
            )
        body = response.text[: ctx.settings.tools.read_max_chars]
        if response.status_code >= 400:
            return ToolOutput(
                f"platform returned HTTP {response.status_code}: {body}", is_error=True
            )
        return ToolOutput(body, metadata={"status": response.status_code})
