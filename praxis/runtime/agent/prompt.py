from __future__ import annotations

import platform
import time
from pathlib import Path

from praxis.runtime.agent.session import Session

BASE_PROMPT = """\
You are Praxis Code, an interactive agent that works inside the user's project using tools.

How to work:
- Read files before you change them. Prefer small, targeted edits over rewrites.
- Use the todo_write tool to track multi-step work; keep exactly one item in progress.
- Record objectives, decisions and important findings in the scratchpad for the next session.
- Use glob and grep to explore instead of guessing paths.
- Run commands with bash. For long-running processes, set run_in_background and read them with
  task_output. Verify your work (run the tests or the program) before saying it is done.
- Put temporary files and throwaway scripts in the scratch folder, not in the project.
- If the task matches a listed skill, load it with the skill tool first.
- In plan mode you may only read. Explore, then call exit_plan_mode with a concrete plan.
- If a tool call is denied, do not retry the same thing; adapt or explain what you need.
- Be concise. Report what you did and what you verified.
"""


def build_system_prompt(session: Session) -> str:
    cfg = session.settings.agent
    if cfg.system_prompt:
        base = cfg.system_prompt
    elif cfg.system_prompt_file:
        base = Path(cfg.system_prompt_file).expanduser().read_text(encoding="utf-8")
    else:
        base = BASE_PROMPT
    parts = [base.strip()]

    if cfg.include_environment:
        parts.append(
            "Environment:\n"
            f"- working directory: {session.cwd}\n"
            f"- platform: {platform.system()} ({platform.release()})\n"
            f"- date: {time.strftime('%Y-%m-%d')}\n"
            f"- permission mode: {session.permissions.mode}\n"
            f"- scratch folder (private temp files, always writable): {session.scratch.path}\n"
            f"- tools: {', '.join(session.tools.names())}"
        )
    if session.memory.text:
        parts.append("Project and user instructions (follow them):\n" + session.memory.text)
    if session.scratchpad and session.settings.scratchpad.include_in_prompt:
        notes = session.scratchpad.prompt_view(include_latest_summary=not session.messages)
        if notes:
            parts.append(
                f"Scratchpad (persistent notes in {session.scratchpad.path.name}; "
                "keep it current with the scratchpad tool):\n" + notes
            )
    query = next(
        (m.text() for m in reversed(session.messages) if m.role == "user" and m.text()), ""
    )
    skills = session.skills.prompt_section(query, session.settings.skills.max_listed)
    if skills:
        parts.append(skills)
    from praxis.runtime.agent.commands.extras import output_style_text

    style = output_style_text(session)
    if style:
        parts.append(f"Output style:\n{style}")
    if session.settings.ui.brief:
        parts.append(
            "Brief mode: the user sees only what you send with send_user_message. Use it for "
            "every update and result they should read; keep other text minimal."
        )
    goal = session.services.get("goal")
    if goal and goal.get("status") == "active":
        crit = "".join(f"\n- {c}" for c in goal.get("criteria", []))
        parts.append(f"Session goal: {goal['goal']}{crit}")
    if session.services.get("deferred_tools"):
        parts.append(
            f"{len(session.services['deferred_tools'])} more tools are deferred; find and load "
            "them with tool_search."
        )
    if session.extra_context:
        parts.append("Additional context from hooks:\n" + "\n".join(session.extra_context))
    if cfg.system_prompt_append:
        parts.append(cfg.system_prompt_append)
    return "\n\n".join(parts)
