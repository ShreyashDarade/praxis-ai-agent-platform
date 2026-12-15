from __future__ import annotations

from typing import Any

from praxis.runtime.kernel.types import ToolOutput
from praxis.runtime.skills.index import render_frontmatter
from praxis.runtime.tools.base import Category, Tool, ToolContext, register_tool


@register_tool
class TodoWrite(Tool):
    name = "todo_write"
    category = Category.META
    description = (
        "Maintain a short task list for multi-step work. Send the FULL list each time; "
        "statuses are pending, in_progress, completed. Keep one item in_progress."
    )
    input_schema = {
        "type": "object",
        "properties": {"todos": {"type": "array", "description": "[{content, status}]"}},
        "required": ["todos"],
    }

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
        todos = args["todos"]
        for item in todos:
            if not isinstance(item, dict) or item.get("status") not in (
                "pending",
                "in_progress",
                "completed",
            ):
                return ToolOutput(
                    "each todo needs {content, status: pending|in_progress|completed}",
                    is_error=True,
                )
        ctx.services["todos"] = todos
        pad = ctx.services.get("scratchpad")
        if pad is not None and ctx.settings.scratchpad.auto_update:
            try:
                pad.sync_tasks(todos)
            except Exception as exc:  # noqa: BLE001 - notes must never fail the todo update
                return ToolOutput(f"todo list updated, but the scratchpad could not be: {exc}")
        marks = {"pending": "[ ]", "in_progress": "[~]", "completed": "[x]"}
        return ToolOutput(
            "\n".join(f"{marks[t['status']]} {t['content']}" for t in todos) or "(empty list)"
        )


@register_tool
class SkillTool(Tool):
    name = "skill"
    category = Category.META
    description = (
        "Load a skill's full instructions by name. Skills are reusable procedures listed in "
        "the system prompt; load one when the task matches its description."
    )
    input_schema = {
        "type": "object",
        "properties": {"name": {"type": "string"}, "args": {"type": "string"}},
        "required": ["name"],
    }

    def match_target(self, args: dict[str, Any]) -> str:
        return str(args.get("name", ""))

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
        index = ctx.service("skills")
        if index.get(args["name"]) is None:
            known = ", ".join(index.names()) or "none"
            return ToolOutput(
                f"unknown or disabled skill '{args['name']}' (available: {known})", is_error=True
            )
        try:
            chain = index.with_dependencies(args["name"])
        except Exception as exc:  # noqa: BLE001 - SkillError: cycle or missing dependency
            return ToolOutput(str(exc), is_error=True)
        parts = [s.render(args.get("args", "") if s.name == args["name"] else "") for s in chain]
        expand = ctx.services.get("expand_skill_shell")
        if expand is not None:
            parts = [await expand(p) for p in parts]
        if len(chain) > 1:
            parts.insert(0, "Loaded with its dependencies: " + " -> ".join(s.name for s in chain))
        return ToolOutput("\n\n---\n\n".join(parts))


@register_tool
class SkillCreate(Tool):
    name = "skill_create"
    category = Category.EDIT  # writes files into the project; approval rules apply
    description = (
        "Create (or, with update=true, publish a new version of) a reusable skill when a "
        "needed capability is missing. Check the listed skills first: duplicates are refused. "
        "Say WHEN to use it in the description; give step-by-step instructions, optional "
        "dependencies (requires) and helper scripts (filename -> content; Python is checked)."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "name": {"type": "string"},
            "description": {"type": "string"},
            "instructions": {"type": "string"},
            "requires": {"type": "array"},
            "scripts": {"type": "object"},
            "update": {"type": "boolean"},
        },
        "required": ["name", "description", "instructions"],
    }

    def _dir(self, args: dict[str, Any], ctx: ToolContext):
        return ctx.resolve(ctx.settings.skills.create_dir) / str(args.get("name", ""))

    def match_target(self, args: dict[str, Any]) -> str:
        return str(args.get("name", ""))

    def paths(self, args: dict[str, Any]) -> list[str]:
        # The skill folder lives under the project's create_dir; the permission engine sees a
        # relative path, so workspace-boundary checks apply as for any other edit.
        name = str(args.get("name", ""))
        return [f".praxis/skills/{name}/SKILL.md"] if name else []

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
        from praxis.runtime.kernel.fs import atomic_write

        index = ctx.service("skills")
        name, description = args["name"].strip(), " ".join(args["description"].split())
        body, requires = args["instructions"], [str(r) for r in (args.get("requires") or [])]
        scripts = {str(k): str(v) for k, v in (args.get("scripts") or {}).items()}
        updating = bool(args.get("update"))
        try:
            index.validate_new(
                name,
                description,
                body,
                requires,
                scripts,
                threshold=ctx.settings.skills.similarity_threshold,
                updating=updating,
            )
        except Exception as exc:  # noqa: BLE001 - SkillError
            return ToolOutput(f"skill not created: {exc}", is_error=True)
        folder = self._dir(args, ctx)
        from praxis.runtime.kernel.fs import is_inside

        if not is_inside(folder, ctx.cwd):
            return ToolOutput("skills.create_dir must be inside the project", is_error=True)
        version = 1
        if updating and (folder / "SKILL.md").exists():
            old = index.all(include_disabled=True)
            current = next((s for s in old if s.name == name), None)
            version = int(current.version) + 1 if current and current.version.isdigit() else 2
            archive = folder / "versions" / f"v{version - 1}"
            archive.mkdir(parents=True, exist_ok=True)
            (archive / "SKILL.md").write_bytes((folder / "SKILL.md").read_bytes())
        meta: dict[str, Any] = {"name": name, "description": description, "version": version}
        if requires:
            meta["requires"] = list(requires)
        files = {"SKILL.md": render_frontmatter(meta, body), **scripts}
        for filename, content in files.items():
            target = folder / filename
            if ctx.checkpointer:
                ctx.checkpointer.snapshot(target)
            atomic_write(target, content.encode("utf-8"))
        index.load_dir(folder.parent, "project")
        return ToolOutput(
            f"skill '{name}' v{version} created at {folder} and activated "
            f"({len(scripts)} script(s)); load it with the skill tool"
        )


@register_tool
class EnterPlanMode(Tool):
    name = "enter_plan_mode"
    category = Category.META
    description = (
        "Switch to plan mode: explore read-only and write a plan before changing anything."
    )
    input_schema = {"type": "object", "properties": {}}

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
        if ctx.request_mode is None:
            return ToolOutput("mode changes are not available here", is_error=True)
        ctx.request_mode("plan")
        return ToolOutput(
            "plan mode on: edits and commands are blocked until you call exit_plan_mode"
        )


@register_tool
class ExitPlanMode(Tool):
    name = "exit_plan_mode"
    category = Category.META
    description = (
        "Present your finished plan for approval. Only call this once the plan is complete. "
        "If approved, edits and commands are enabled."
    )
    input_schema = {
        "type": "object",
        "properties": {"plan": {"type": "string", "description": "the plan, in markdown"}},
        "required": ["plan"],
    }

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
        get_mode = ctx.services.get("get_mode")
        if get_mode is not None and get_mode() != "plan":
            return ToolOutput(
                "you are not in plan mode; just do the work, or call enter_plan_mode first",
                is_error=True,
            )
        approval = ctx.services.get("plan_approval")
        if approval is None:
            return ToolOutput("plan approval is not available in this session", is_error=True)
        approved, feedback = await approval(args["plan"])
        if not approved:
            return ToolOutput(f"plan rejected. {feedback}".strip(), is_error=True)
        return ToolOutput("plan approved; you may now make changes", metadata={"approved": True})
