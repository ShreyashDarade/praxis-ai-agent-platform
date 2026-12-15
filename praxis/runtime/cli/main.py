"""`praxis code` command line (Typer).

    praxis code                         interactive session
    praxis code -p "fix the tests"      one-shot, prints the answer
    praxis code cmd "/plugin list"      run any slash command without a model
    praxis code serve [--stdio]         HTTP server, or JSON-RPC over stdio for IDEs
    praxis code config [--reference]    effective settings, or every setting documented

Any setting can be changed from here without a file: `--set permissions.mode=plan`.
The session options below are accepted before or after a subcommand.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import sys
import time
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Annotated, Any

import typer
from rich.console import Console

from praxis.runtime.config import load_settings
from praxis.runtime.kernel.errors import RuntimeFault


class Mode(str, Enum):
    read_only = "read_only"
    default = "default"
    accept_edits = "accept_edits"
    plan = "plan"
    auto = "auto"
    dont_ask = "dont_ask"
    bypass = "bypass"


class Provider(str, Enum):
    anthropic = "anthropic"
    openai = "openai"
    scripted = "scripted"


class OutputFormat(str, Enum):
    text = "text"
    json = "json"
    stream_json = "stream-json"


# -- shared session options (declared once, used by every command) ------------ #

CwdOpt = Annotated[str | None, typer.Option("--cwd", help="working directory (default: current)")]
ModeOpt = Annotated[Mode | None, typer.Option("--mode", help="permission mode")]
ModelOpt = Annotated[str | None, typer.Option("--model", help="model name, e.g. gpt-6-luna")]
ProviderOpt = Annotated[Provider | None, typer.Option("--provider")]
AllowOpt = Annotated[
    list[str] | None, typer.Option("--allow", metavar="RULE", help="add an allow rule")
]
DenyOpt = Annotated[
    list[str] | None, typer.Option("--deny", metavar="RULE", help="add a deny rule")
]
SetOpt = Annotated[
    list[str] | None,
    typer.Option(
        "--set", metavar="KEY=VALUE", help="override any setting, e.g. context.window_tokens=50000"
    ),
]


@dataclass
class Options:
    cwd: str | None = None
    mode: Mode | None = None
    model: str | None = None
    provider: Provider | None = None
    allow: list[str] = field(default_factory=list)
    deny: list[str] = field(default_factory=list)
    set: list[str] = field(default_factory=list)
    host: str | None = None
    port: int | None = None
    extra: dict[str, Any] = field(default_factory=dict)  # overrides built from session flags

    def merged(self, **later: Any) -> Options:
        """These options with a subcommand's own values layered on top."""
        out = Options(**self.__dict__)
        for key, value in later.items():
            if isinstance(value, list):
                setattr(out, key, [*getattr(out, key), *value])
            elif value is not None:
                setattr(out, key, value)
        return out


def _parse_set(items: list[str]) -> dict[str, Any]:
    overrides: dict[str, Any] = {}
    for item in items:
        key, sep, raw = item.partition("=")
        if not sep or not key:
            raise typer.BadParameter(f"--set needs key=value, got {item!r}")
        try:
            value: Any = json.loads(raw)
        except json.JSONDecodeError:
            value = raw
        node = overrides
        *parents, leaf = key.split(".")
        for part in parents:
            node = node.setdefault(part, {})
        node[leaf] = value
    return overrides


def _merge(base: dict[str, Any], extra: dict[str, Any]) -> dict[str, Any]:
    for key, value in extra.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            _merge(base[key], value)
        elif isinstance(value, list) and isinstance(base.get(key), list):
            base[key] = base[key] + value
        else:
            base[key] = value
    return base


def overrides_from(opts: Options) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if opts.mode:
        out.setdefault("permissions", {})["mode"] = opts.mode.value
        if opts.mode is Mode.bypass:
            out["permissions"]["allow_bypass"] = True  # an explicit CLI flag is the opt-in
    if opts.model:
        out.setdefault("model", {})["name"] = opts.model
    if opts.provider:
        out.setdefault("model", {})["provider"] = opts.provider.value
    if opts.allow:
        out.setdefault("permissions", {})["allow"] = list(opts.allow)
    if opts.deny:
        out.setdefault("permissions", {})["deny"] = list(opts.deny)
    if opts.host or opts.port is not None:
        server = out.setdefault("server", {})
        if opts.host:
            server["host"] = opts.host
        if opts.port is not None:
            server["port"] = opts.port
    out = _merge(out, opts.extra)
    return _merge(out, _parse_set(opts.set))


_err = Console(stderr=True, highlight=False)


def _run(coro_factory) -> None:
    """Runs one async entry point; maps runtime faults and Ctrl+C to exit codes."""
    try:
        code = asyncio.run(coro_factory())
    except RuntimeFault as exc:
        _err.print(f"[bold red]error:[/] {exc}", markup=True)
        raise typer.Exit(2) from exc
    except KeyboardInterrupt:
        raise typer.Exit(130) from None
    raise typer.Exit(code or 0)


app = typer.Typer(
    name="praxis code",
    help=__doc__,
    add_completion=False,
    no_args_is_help=False,
    rich_markup_mode="rich",
    context_settings={"help_option_names": ["-h", "--help"]},
)


@app.callback(invoke_without_command=True)
def session(
    ctx: typer.Context,
    prompt: Annotated[
        str | None,
        typer.Option("-p", "--print", help="run one prompt non-interactively ('-' reads stdin)"),
    ] = None,
    output_format: Annotated[OutputFormat, typer.Option("--output-format")] = OutputFormat.text,
    input_format: Annotated[
        str, typer.Option("--input-format", help="text | stream-json (one JSON message per line)")
    ] = "text",
    json_schema: Annotated[
        str | None, typer.Option("--json-schema", help="JSON schema the final answer must match")
    ] = None,
    resume: Annotated[
        str | None,
        typer.Option("-r", "--resume", metavar="SESSION_ID", help="continue a saved session"),
    ] = None,
    continue_: Annotated[
        bool, typer.Option("-c", "--continue", help="continue the latest session in this folder")
    ] = False,
    session_id: Annotated[
        str | None, typer.Option("--session-id", help="id for a new session")
    ] = None,
    name: Annotated[str | None, typer.Option("-n", "--name", help="title for the session")] = None,
    fallback_model: Annotated[
        list[str] | None,
        typer.Option("--fallback-model", help="tried when the model is unavailable"),
    ] = None,
    effort: Annotated[
        str | None, typer.Option("--effort", help="low|medium|high|xhigh|max")
    ] = None,
    system_prompt: Annotated[str | None, typer.Option("--system-prompt")] = None,
    append_system_prompt: Annotated[str | None, typer.Option("--append-system-prompt")] = None,
    max_budget_usd: Annotated[float | None, typer.Option("--max-budget-usd")] = None,
    tools: Annotated[
        str | None,
        typer.Option("--tools", help='comma list of tools, "" for none, "default" for all'),
    ] = None,
    allowed_tools: Annotated[
        list[str] | None, typer.Option("--allowed-tools", help="allow rules that need no prompt")
    ] = None,
    disallowed_tools: Annotated[
        list[str] | None, typer.Option("--disallowed-tools", help="tools to remove")
    ] = None,
    add_dir: Annotated[
        list[str] | None, typer.Option("--add-dir", help="extra folders the agent may use")
    ] = None,
    mcp_config: Annotated[
        list[str] | None, typer.Option("--mcp-config", help="JSON file(s) with mcpServers")
    ] = None,
    strict_mcp_config: Annotated[
        bool, typer.Option("--strict-mcp-config", help="use only --mcp-config servers")
    ] = False,
    agent_type: Annotated[
        str | None, typer.Option("--agent", help="run as a custom agent type")
    ] = None,
    bare: Annotated[
        bool, typer.Option("--bare", help="no memory files, hooks, plugins, skills or MCP")
    ] = False,
    safe_mode: Annotated[bool, typer.Option("--safe-mode", help="--bare and read-only")] = False,
    debug: Annotated[bool, typer.Option("-d", "--debug", help="debug logging to stderr")] = False,
    background: Annotated[
        str | None,
        typer.Option("--bg", "--background", help="run this prompt in a background session"),
    ] = None,
    worktree: Annotated[
        str | None,
        typer.Option("-w", "--worktree", help="work in a new git worktree with this name"),
    ] = None,
    cwd: CwdOpt = None,
    mode: ModeOpt = None,
    model: ModelOpt = None,
    provider: ProviderOpt = None,
    allow: AllowOpt = None,
    deny: DenyOpt = None,
    set_: SetOpt = None,
) -> None:
    """Interactive session, or one prompt with -p."""
    extra = session_overrides(
        fallback_model=fallback_model,
        effort=effort,
        system_prompt=system_prompt,
        append_system_prompt=append_system_prompt,
        max_budget_usd=max_budget_usd,
        tools=tools,
        allowed_tools=allowed_tools,
        disallowed_tools=disallowed_tools,
        add_dir=add_dir,
        mcp_config=mcp_config,
        strict_mcp_config=strict_mcp_config,
        agent_type=agent_type,
        bare=bare or safe_mode,
        safe_mode=safe_mode,
    )
    ctx.obj = Options(cwd, mode, model, provider, allow or [], deny or [], set_ or [], extra=extra)
    if ctx.invoked_subcommand is not None:
        return
    if debug:
        import logging

        logging.basicConfig(level=logging.DEBUG, stream=sys.stderr)
    if background is not None:
        from praxis.runtime.cli.daemon import start_background

        loaded = load_settings(ctx.obj.cwd, overrides=overrides_from(ctx.obj))
        started = start_background(
            loaded.settings,
            ctx.obj.cwd,
            background,
            mode=mode.value if mode else None,
            name=name,
            worktree=worktree,
        )
        sys.stdout.write(
            f"started {started['id']} in the background; praxis code attach {started['id']}\n"
        )
        raise typer.Exit(0)

    async def main() -> int:
        from praxis.runtime.agent import build_agent

        loaded = load_settings(ctx.obj.cwd, overrides=overrides_from(ctx.obj))
        resume_id = resume
        if continue_ and not resume_id:
            resume_id = latest_session(loaded.settings, ctx.obj.cwd)
            if resume_id is None:
                _err.print("no earlier session in this folder; starting a new one")
        agent = await build_agent(
            loaded.settings,
            ctx.obj.cwd,
            resume=bool(resume_id),
            session_id=resume_id or session_id,
        )
        agent.session.services["config_sources"] = loaded.sources
        if name:
            from praxis.runtime.agent.commands.sessions import set_title

            set_title(agent.session, name)
        if worktree:
            out = await agent.invoke_tool("enter_worktree", {"name": worktree}, approved=True)
            _err.print(out.text)
        if prompt is not None:
            from praxis.runtime.cli.headless import run_headless

            text = sys.stdin.read() if prompt == "-" else prompt
            schema = json.loads(json_schema) if json_schema else None
            return await run_headless(
                agent, text, output_format.value, input_format=input_format, schema=schema
            )
        from praxis.runtime.cli.repl import run_repl

        await run_repl(agent)
        return 0

    _run(main)


def session_overrides(**f: Any) -> dict[str, Any]:
    """Settings overrides from the session flags (Claude-Code-style names)."""
    out: dict[str, Any] = {}

    def put(section: str, key: str, value: Any) -> None:
        out.setdefault(section, {})[key] = value

    if f["fallback_model"]:
        put("model", "fallback_models", list(f["fallback_model"]))
    if f["effort"]:
        put("model", "effort", f["effort"])
    if f["max_budget_usd"] is not None:
        put("model", "max_budget_usd", f["max_budget_usd"])
    if f["system_prompt"] is not None:
        put("agent", "system_prompt", f["system_prompt"])
    if f["append_system_prompt"]:
        put("agent", "system_prompt_append", f["append_system_prompt"])
    if f["agent_type"]:
        put("agent", "agent_type", f["agent_type"])
    if f["tools"] is not None:
        value = f["tools"].strip()
        put(
            "tools",
            "enabled",
            None if value == "default" else [t.strip() for t in value.split(",") if t.strip()],
        )
    if f["disallowed_tools"]:
        put("tools", "disabled", list(f["disallowed_tools"]))
    if f["allowed_tools"]:
        put("permissions", "allow", list(f["allowed_tools"]))
    if f["add_dir"]:
        put("permissions", "additional_dirs", [str(Path(d).resolve()) for d in f["add_dir"]])
    if f["mcp_config"]:
        servers: dict[str, Any] = {}
        for path in f["mcp_config"]:
            raw = Path(path).read_text(encoding="utf-8") if Path(path).is_file() else path
            data = json.loads(raw)
            for key, cfg in (data.get("mcpServers") or data.get("servers") or {}).items():
                cfg = dict(cfg)
                cfg.setdefault("type", "http" if cfg.get("url") else "stdio")
                servers[key] = cfg
        put("mcp", "servers", servers)
        if f["strict_mcp_config"]:
            put("mcp", "project_files", False)
    if f["bare"]:
        put("memory", "enabled", False)
        put("hooks", "enabled", False)
        put("skills", "enabled", False)
        put("mcp", "enabled", False)
        put("plugins", "enabled", ["-none-"])
    if f["safe_mode"]:
        put("permissions", "mode", "read_only")
    return out


def latest_session(settings, cwd: str | None) -> str | None:
    """The most recent saved session started in this folder (else the most recent at all)."""
    from praxis.runtime.config import runtime_home

    home = runtime_home({"PRAXIS_CODE_HOME": settings.home} if settings.home else {})
    root = Path(cwd or ".").resolve()
    sessions = [p for p in (home / "sessions").glob("*") if (p / "transcript.jsonl").is_file()]
    sessions.sort(key=lambda p: (p / "transcript.jsonl").stat().st_mtime, reverse=True)
    for path in sessions:
        try:
            meta = json.loads((path / "meta.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if Path(meta.get("cwd", "")).resolve() == root:
            return path.name
    return sessions[0].name if sessions else None


@app.command()
def serve(
    ctx: typer.Context,
    stdio: Annotated[bool, typer.Option("--stdio", help="JSON-RPC over stdio (for IDEs)")] = False,
    host: Annotated[str | None, typer.Option("--host")] = None,
    port: Annotated[int | None, typer.Option("--port", min=0, max=65535)] = None,
    cwd: CwdOpt = None,
    mode: ModeOpt = None,
    model: ModelOpt = None,
    provider: ProviderOpt = None,
    allow: AllowOpt = None,
    deny: DenyOpt = None,
    set_: SetOpt = None,
) -> None:
    """HTTP server, or JSON-RPC over stdio with --stdio."""
    opts = ctx.obj.merged(
        cwd=cwd,
        mode=mode,
        model=model,
        provider=provider,
        allow=allow or [],
        deny=deny or [],
        set=set_ or [],
        host=host,
        port=port,
    )

    async def main() -> int:
        from praxis.runtime.server import serve_http, serve_stdio

        loaded = load_settings(opts.cwd, overrides=overrides_from(opts))
        return await (serve_stdio(loaded) if stdio else serve_http(loaded))

    _run(main)


@app.command(context_settings={"allow_extra_args": True, "ignore_unknown_options": True})
def cmd(
    ctx: typer.Context,
    command: Annotated[list[str], typer.Argument(help='slash command, e.g. "/plugin list"')],
    cwd: CwdOpt = None,
    set_: SetOpt = None,
) -> None:
    """Run one slash command without a model."""
    opts = ctx.obj.merged(cwd=cwd, set=set_ or [])
    words = [*command, *ctx.args]
    line = " ".join(words)
    line = line if line.startswith("/") else "/" + line

    async def main() -> int:
        from praxis.runtime.agent import build_agent
        from praxis.runtime.models.scripted import ScriptedModel

        loaded = load_settings(opts.cwd, overrides=overrides_from(opts))
        agent = await build_agent(loaded.settings, opts.cwd, model=ScriptedModel([]))
        agent.session.services["config_sources"] = loaded.sources
        result = await agent.commands.dispatch(line)
        sys.stdout.write(result.output + "\n")
        await agent.close()
        return 0

    _run(main)


@app.command()
def config(
    ctx: typer.Context,
    reference: Annotated[bool, typer.Option("--reference", help="document every setting")] = False,
    cwd: CwdOpt = None,
    set_: SetOpt = None,
) -> None:
    """Print the effective settings (or, with --reference, every setting)."""
    if reference:
        from praxis.runtime.config.reference import render_markdown

        sys.stdout.write(render_markdown() + "\n")
        raise typer.Exit(0)
    opts = ctx.obj.merged(cwd=cwd, set=set_ or [])
    try:
        loaded = load_settings(opts.cwd, overrides=overrides_from(opts))
    except RuntimeFault as exc:
        _err.print(f"[bold red]error:[/] {exc}", markup=True)
        raise typer.Exit(2) from exc
    sys.stdout.write(json.dumps(loaded.settings.model_dump(), indent=2, default=str) + "\n")


mcp_app = typer.Typer(
    help="Manage MCP servers, or serve Praxis tools over MCP.", no_args_is_help=True
)
app.add_typer(mcp_app, name="mcp")


def _mcp_servers(cwd: str | None) -> dict:
    from praxis.runtime.mcp import project_servers

    loaded = load_settings(cwd)
    servers = {n: c.model_dump() for n, c in loaded.settings.mcp.servers.items()}
    root = Path(cwd or ".").resolve()
    for name, cfg in project_servers(root).items():
        servers.setdefault(name, cfg.model_dump())
    return servers


@mcp_app.command("list")
def mcp_list(cwd: CwdOpt = None) -> None:
    """List configured MCP servers (settings, .mcp.json and .praxis/mcp.json)."""
    servers = _mcp_servers(cwd)
    if not servers:
        sys.stdout.write("no MCP servers configured\n")
        return
    for name, cfg in servers.items():
        target = cfg.get("url") or " ".join([cfg.get("command") or "", *cfg.get("args", [])])
        sys.stdout.write(f"{name:<18} {cfg['type']:<5} {target}\n")


@mcp_app.command("get")
def mcp_get(name: str, cwd: CwdOpt = None) -> None:
    """Show one server's configuration."""
    servers = _mcp_servers(cwd)
    if name not in servers:
        _err.print(f"no MCP server '{name}'")
        raise typer.Exit(1)
    sys.stdout.write(json.dumps(servers[name], indent=2) + "\n")


@mcp_app.command("add", context_settings={"allow_extra_args": True, "ignore_unknown_options": True})
def mcp_add(
    ctx: typer.Context,
    name: str,
    target: Annotated[str, typer.Argument(help="command for stdio, or URL for http/sse")],
    transport: Annotated[
        str, typer.Option("-t", "--transport", help="stdio | http | sse")
    ] = "stdio",
    env: Annotated[list[str] | None, typer.Option("-e", "--env", metavar="KEY=VALUE")] = None,
    header: Annotated[
        list[str] | None, typer.Option("-H", "--header", metavar="Name: value")
    ] = None,
    cwd: CwdOpt = None,
) -> None:
    """Add a server to this project's .praxis/mcp.json (extra words are the command's args)."""
    from praxis.runtime.agent.commands.integrations import save_server

    entry: dict[str, Any] = {"type": transport}
    if transport == "stdio":
        entry.update(command=target, args=list(ctx.args))
    else:
        entry["url"] = target
    if env:
        entry["env"] = dict(item.split("=", 1) for item in env)
    if header:
        entry["headers"] = {k.strip(): v.strip() for k, v in (h.split(":", 1) for h in header)}
    path = save_server(Path(cwd or ".").resolve(), name, entry)
    sys.stdout.write(f"added '{name}' to {path}\n")


@mcp_app.command("add-json")
def mcp_add_json(name: str, config_json: str, cwd: CwdOpt = None) -> None:
    """Add a server from a JSON object, e.g. '{"command":"npx","args":["-y","server"]}'."""
    from praxis.runtime.agent.commands.integrations import save_server
    from praxis.runtime.config.schema import McpServerConfig

    entry = json.loads(config_json)
    entry.setdefault("type", "http" if entry.get("url") else "stdio")
    McpServerConfig.model_validate(entry)
    path = save_server(Path(cwd or ".").resolve(), name, entry)
    sys.stdout.write(f"added '{name}' to {path}\n")


@mcp_app.command("remove")
def mcp_remove(name: str, cwd: CwdOpt = None) -> None:
    """Remove a server from this project's .praxis/mcp.json."""
    from praxis.runtime.agent.commands.integrations import save_server

    save_server(Path(cwd or ".").resolve(), name, None)
    sys.stdout.write(f"removed '{name}'\n")


@mcp_app.command("serve")
def mcp_serve(ctx: typer.Context, cwd: CwdOpt = None, mode: ModeOpt = None) -> None:
    """Serve this runtime's tools to an MCP client over stdio."""
    opts = (
        ctx.obj.merged(cwd=cwd, mode=mode)
        if ctx.obj
        else Options(cwd, mode, None, None, [], [], [])
    )

    async def main() -> int:
        from praxis.runtime.agent import build_agent
        from praxis.runtime.mcp.server import serve_stdio
        from praxis.runtime.models.scripted import ScriptedModel

        loaded = load_settings(opts.cwd, overrides=overrides_from(opts))
        agent = await build_agent(loaded.settings, opts.cwd, model=ScriptedModel([]))
        try:
            await serve_stdio(agent)
        finally:
            await agent.close()
        return 0

    _run(main)


@app.command("doctor")
def doctor_cli(ctx: typer.Context, cwd: CwdOpt = None) -> None:
    """Check the installation and settings (no model is called)."""
    _slash(ctx, "/doctor", cwd)


def _slash(ctx: typer.Context, line: str, cwd: str | None) -> None:
    opts = ctx.obj.merged(cwd=cwd) if ctx.obj else Options(cwd)

    async def main() -> int:
        from praxis.runtime.agent import build_agent
        from praxis.runtime.models.scripted import ScriptedModel

        loaded = load_settings(opts.cwd, overrides=overrides_from(opts))
        agent = await build_agent(loaded.settings, opts.cwd, model=ScriptedModel([]))
        result = await agent.commands.dispatch(line)
        sys.stdout.write(result.output + "\n")
        await agent.close()
        return 0

    _run(main)


@app.command("purge")
def purge(
    path: Annotated[str | None, typer.Argument(help="only sessions started in this folder")] = None,
    all_: Annotated[bool, typer.Option("--all", help="every saved session")] = False,
    dry_run: Annotated[bool, typer.Option("--dry-run")] = False,
    yes: Annotated[bool, typer.Option("-y", "--yes")] = False,
) -> None:
    """Delete saved transcripts, task logs and file history."""
    from praxis.runtime.config import runtime_home

    loaded = load_settings(path)
    home = runtime_home({"PRAXIS_CODE_HOME": loaded.settings.home} if loaded.settings.home else {})
    root = Path(path).resolve() if path else Path.cwd().resolve()
    victims = []
    for session_dir in sorted((home / "sessions").glob("*")):
        try:
            meta = json.loads((session_dir / "meta.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            meta = {}
        if all_ or Path(meta.get("cwd", "~nowhere")).resolve() == root:
            victims.append(session_dir)
    for v in victims:
        sys.stdout.write(f"{'would delete' if dry_run else 'delete'} {v}\n")
    if dry_run or not victims:
        sys.stdout.write(f"{len(victims)} session(s)\n")
        return
    if not yes and not typer.confirm(f"delete {len(victims)} session(s)?"):
        raise typer.Exit(1)
    import shutil

    for v in victims:
        shutil.rmtree(v, ignore_errors=True)
    sys.stdout.write(f"deleted {len(victims)} session(s)\n")


@app.command("import")
def import_cmd(
    source: Annotated[str, typer.Argument(help="claude | codex | gemini | cursor")],
    cwd: CwdOpt = None,
    dry_run: Annotated[bool, typer.Option("--dry-run")] = False,
    yes: Annotated[bool, typer.Option("-y", "--yes")] = False,
) -> None:
    """Import MCP servers, instruction files, rules and commands from another agent."""
    from praxis.runtime.cli.importer import apply_plan, build_plan

    root = Path(cwd or ".").resolve()
    plan = build_plan(source, root, Path.home())
    sys.stdout.write(plan.describe() + "\n")
    if dry_run or plan.empty():
        return
    if not yes and not typer.confirm("apply these changes?"):
        raise typer.Exit(1)
    for line in apply_plan(plan, root):
        sys.stdout.write(f"done: {line}\n")


@app.command("update")
def update(check: Annotated[bool, typer.Option("--check", help="only report")] = False) -> None:
    """Update Praxis with pip (the installer for the desktop build updates itself)."""
    from importlib.metadata import PackageNotFoundError, version

    try:
        current = version("praxis-platform")
    except PackageNotFoundError:
        current = "unknown (running from source)"
    sys.stdout.write(f"installed: {current}\n")
    if check:
        return
    import subprocess

    code = subprocess.call([sys.executable, "-m", "pip", "install", "--upgrade", "praxis-platform"])
    raise typer.Exit(code)


auto_app = typer.Typer(
    help="Inspect and tune the auto-mode classifier rules.", no_args_is_help=True
)
app.add_typer(auto_app, name="auto-mode")


@auto_app.command("defaults")
def auto_defaults() -> None:
    """Print the built-in allow / soft-deny / hard-deny rules."""
    from praxis.runtime.config.schema import AUTO_MODE_DEFAULTS

    for key, rules in AUTO_MODE_DEFAULTS.items():
        sys.stdout.write(f"{key}:\n" + "".join(f"  - {r}\n" for r in rules))


@auto_app.command("config")
def auto_config(cwd: CwdOpt = None) -> None:
    """Print the effective auto-mode configuration (with $defaults expanded)."""
    from praxis.runtime.permissions.classifier import effective_rules

    cfg = load_settings(cwd).settings.permissions.auto_mode
    sys.stdout.write(
        json.dumps({**cfg.model_dump(), "effective": effective_rules(cfg)}, indent=2) + "\n"
    )


@auto_app.command("reset")
def auto_reset(cwd: CwdOpt = None) -> None:
    """Remove the project's auto_mode overrides from .praxis/settings.local.toml."""
    import re as _re

    path = Path(cwd or ".").resolve() / ".praxis" / "settings.local.toml"
    if not path.is_file():
        sys.stdout.write("nothing to reset\n")
        return
    text = path.read_text(encoding="utf-8")
    text = _re.sub(r"\[permissions\.auto_mode\][^\[]*", "", text)
    path.write_text(text, encoding="utf-8")
    sys.stdout.write("auto-mode rules reset to the defaults\n")


@auto_app.command("critique")
def auto_critique(ctx: typer.Context, cwd: CwdOpt = None) -> None:
    """Ask the model to review the auto-mode rules for gaps and risky allowances."""
    opts = ctx.obj.merged(cwd=cwd) if ctx.obj else Options(cwd)

    async def main() -> int:
        from praxis.runtime.kernel.types import Message
        from praxis.runtime.models.base import ModelRequest
        from praxis.runtime.models.factory import create_model
        from praxis.runtime.permissions.classifier import effective_rules

        loaded = load_settings(opts.cwd, overrides=overrides_from(opts))
        rules = effective_rules(loaded.settings.permissions.auto_mode)
        model = create_model(loaded.settings.model)
        reply = await model.complete(
            ModelRequest(
                system="You review permission rules for an autonomous coding agent. Point out "
                "allowances that are too broad, missing hard denies, and contradictions. Be brief.",
                messages=[Message.user(json.dumps(rules, indent=2))],
                max_tokens=800,
            )
        )
        sys.stdout.write("".join(b.get("text", "") for b in reply.blocks) + "\n")
        return 0

    _run(main)


def _daemon(cwd: str | None = None):
    from praxis.runtime.cli.daemon import Daemon

    daemon = Daemon(load_settings(cwd).settings)
    if not daemon.alive():
        _err.print('no daemon is running (start one with: praxis code --bg "<prompt>")')
        raise typer.Exit(1)
    return daemon


@app.command("agents")
def agents_cmd(
    all_: Annotated[bool, typer.Option("--all", help="include stopped sessions")] = False,
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """List background sessions of the local daemon."""
    with _daemon().client() as c:
        rows = c.get("/v1/registry").json()["sessions"]
    rows = [r for r in rows if all_ or r["status"] == "running"]
    if as_json:
        sys.stdout.write(json.dumps(rows, indent=1) + "\n")
        return
    if not rows:
        sys.stdout.write("no background sessions\n")
    for r in rows:
        state = (
            r["status"]
            + (" (busy)" if r.get("busy") else "")
            + (f" ({r['pending']} waiting)" if r.get("pending") else "")
        )
        sys.stdout.write(
            f"{r['id']}  {state:<18} {r.get('title', '')[:40]:<40} {r.get('cwd', '')}\n"
        )


@app.command("logs")
def logs_cmd(
    session_id: str,
    follow: Annotated[bool, typer.Option("-f", "--follow")] = False,
) -> None:
    """Print a background session's recent output."""
    from praxis.runtime.cli.daemon import render_event

    with _daemon().client() as c:
        after = 0
        while True:
            data = c.get(f"/v1/sessions/{session_id}/events", params={"after": after})
            if data.status_code == 404:
                _err.print(f"no running session '{session_id}'")
                raise typer.Exit(1)
            body = data.json()
            for event in body["events"]:
                line = render_event(event)
                if line:
                    sys.stdout.write(line + "\n")
            after = body["next"]
            sys.stdout.flush()
            if not follow:
                return
            time.sleep(1)


@app.command("attach")
def attach_cmd(session_id: str) -> None:
    """Follow a background session and talk to it (Ctrl+C detaches; the session keeps running)."""
    import threading

    from praxis.runtime.cli.daemon import render_event

    daemon = _daemon()
    stop = threading.Event()
    pending: dict[str, str] = {}

    def follow() -> None:
        after = 0
        with daemon.client() as c:
            while not stop.is_set():
                try:
                    body = c.get(
                        f"/v1/sessions/{session_id}/events", params={"after": after}
                    ).json()
                except Exception:  # noqa: BLE001
                    time.sleep(1)
                    continue
                for event in body.get("events", []):
                    if event.get("kind") == "permission_request":
                        pending["id"] = event["data"]["id"]
                    line = render_event(event)
                    if line:
                        sys.stdout.write(line + "\n")
                after = body.get("next", after)
                sys.stdout.flush()
                time.sleep(0.7)

    thread = threading.Thread(target=follow, daemon=True)
    thread.start()
    sys.stdout.write(
        f"attached to {session_id}. Type a message, y/n to answer a prompt, Ctrl+C to detach.\n"
    )
    try:
        with daemon.client() as c:
            for line in sys.stdin:
                text = line.strip()
                if not text:
                    continue
                if pending.get("id") and text.lower() in ("y", "yes", "n", "no", "a", "always"):
                    allow = text.lower() in ("y", "yes", "a", "always")
                    c.post(
                        f"/v1/sessions/{session_id}/permissions/{pending.pop('id')}",
                        json={"allow": allow, "remember": text.lower().startswith("a")},
                    )
                    continue
                r = c.post(
                    f"/v1/sessions/{session_id}/messages", json={"text": text, "background": True}
                )
                if r.status_code == 409:
                    sys.stdout.write("(busy: wait for the turn to finish)\n")
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        sys.stdout.write("\ndetached; the session keeps running\n")


@app.command("stop")
def stop_cmd(session_id: str) -> None:
    """Stop a background session (its transcript is kept for respawn / --resume)."""
    with _daemon().client() as c:
        r = c.delete(f"/v1/sessions/{session_id}")
    sys.stdout.write("stopped\n" if r.status_code == 200 else f"not running: {session_id}\n")


@app.command("respawn")
def respawn_cmd(
    session_id: Annotated[str | None, typer.Argument()] = None,
    all_: Annotated[bool, typer.Option("--all")] = False,
) -> None:
    """Restart stopped background sessions on the current version."""
    from praxis.runtime.cli.daemon import Daemon

    daemon = Daemon(load_settings(None).settings)
    daemon.ensure()
    with daemon.client() as c:
        rows = c.get("/v1/registry").json()["sessions"]
        targets = [r["id"] for r in rows if r["status"] == "stopped"] if all_ else [session_id]
        for sid in [t for t in targets if t]:
            r = c.post(f"/v1/sessions/{sid}/respawn")
            sys.stdout.write(f"{sid}: {'respawned' if r.status_code == 200 else r.text}\n")


@app.command("rm")
def rm_cmd(
    session_id: str,
    force_remove_worktree: Annotated[bool, typer.Option("--force-remove-worktree")] = False,
) -> None:
    """Remove a background session from the daemon (and its worktree); the transcript stays."""
    with _daemon().client() as c:
        status = c.get(f"/v1/sessions/{session_id}")
        if status.status_code == 200 and force_remove_worktree:
            c.post(
                f"/v1/sessions/{session_id}/tools/exit_worktree",
                json={"args": {"name": "", "remove": True}, "approved": True},
            )
        c.delete(f"/v1/registry/{session_id}")
    sys.stdout.write(f"removed {session_id} (transcript kept)\n")


@app.command("daemon")
def daemon_cmd(
    action: Annotated[str, typer.Argument(help="status | start | stop")] = "status",
) -> None:
    """Show, start or stop the local daemon that hosts background sessions."""
    from praxis.runtime.cli.daemon import Daemon

    daemon = Daemon(load_settings(None).settings)
    if action == "start":
        info = daemon.ensure()
        sys.stdout.write(f"daemon on 127.0.0.1:{info['port']} (pid {info['pid']})\n")
    elif action == "stop":
        sys.stdout.write("stopped\n" if daemon.shutdown() else "not running\n")
    else:
        info = daemon.info()
        alive = daemon.alive()
        sys.stdout.write(
            f"daemon {'running' if alive else 'not running'}"
            + (f" on 127.0.0.1:{info['port']} (pid {info['pid']})" if alive and info else "")
            + "\n"
        )


@app.command("remote-control")
def remote_control(
    lan: Annotated[
        bool, typer.Option("--lan", help="reachable from other devices on this network")
    ] = False,
) -> None:
    """Control background sessions from a browser (this machine, or your network with --lan)."""
    from praxis.runtime.cli.daemon import Daemon, lan_address

    daemon = Daemon(load_settings(None).settings)
    info = daemon.ensure(host="0.0.0.0" if lan else "127.0.0.1")
    host = lan_address() if lan else "127.0.0.1"
    sys.stdout.write(
        f"open: http://{host}:{info['port']}/ide#token={info['token']}\n"
        "The token is in the link's #fragment (browsers do not send it to servers). Anyone "
        "with the link can control your sessions: share it only with yourself.\n"
        + ("Stop network access with: praxis code daemon stop\n" if lan else "")
    )


@app.command("teleport")
def teleport(
    session_id: str,
    to: Annotated[str | None, typer.Option("--to", help="URL of the target Praxis server")] = None,
    from_: Annotated[
        str | None, typer.Option("--from", help="pull the session from this server")
    ] = None,
    token: Annotated[
        str | None, typer.Option("--token", help="the other server's bearer token")
    ] = None,
    cwd: Annotated[str | None, typer.Option("--cwd", help="folder on the receiving side")] = None,
) -> None:
    """Move a session (its conversation) between this daemon and another Praxis server."""
    import httpx

    from praxis.runtime.cli.daemon import Daemon

    local = Daemon(load_settings(None).settings)
    local.ensure()
    remote = httpx.Client(
        base_url=(to or from_ or "").rstrip("/"),
        timeout=60,
        headers={"Authorization": f"Bearer {token}"} if token else {},
    )
    with local.client() as here, remote:
        source, target = (here, remote) if to else (remote, here)
        if to and session_id not in here.get("/v1/sessions").json()["sessions"]:
            here.post(f"/v1/sessions/{session_id}/respawn")
        bundle = source.get(f"/v1/sessions/{session_id}/bundle")
        bundle.raise_for_status()
        data = bundle.json()
        made = target.post(
            "/v1/import",
            json={
                "transcript": data["transcript"],
                "meta": data["meta"],
                "cwd": cwd,
                "keep_id": session_id,
            },
        )
        if made.status_code >= 400:
            _err.print(f"the target refused: {made.text}")
            raise typer.Exit(1)
    sys.stdout.write(f"teleported {session_id} {'to ' + to if to else 'here from ' + from_}\n")


triggers_app = typer.Typer(
    help="Named prompts started by a webhook or on demand.", no_args_is_help=True
)
app.add_typer(triggers_app, name="triggers")


@triggers_app.command("list")
def triggers_list() -> None:
    with _daemon().client() as c:
        for t in c.get("/v1/triggers").json()["triggers"]:
            sys.stdout.write(
                f"{t['id']}  {'on ' if t['enabled'] else 'off'}  runs={t['runs']:<3} {t['name']}\n"
            )


@triggers_app.command("create")
def triggers_create(name: str, prompt: str, cwd: CwdOpt = None, mode: ModeOpt = None) -> None:
    from praxis.runtime.cli.daemon import Daemon

    daemon = Daemon(load_settings(cwd).settings)
    info = daemon.ensure(cwd)
    with daemon.client() as c:
        t = c.post(
            "/v1/triggers",
            json={
                "name": name,
                "prompt": prompt,
                "cwd": str(Path(cwd or ".").resolve()),
                "mode": mode.value if mode else None,
            },
        ).json()
    sys.stdout.write(
        f"created {t['id']}\nwebhook: POST http://127.0.0.1:{info['port']}{t['webhook']}\n"
        f"header:  X-Praxis-Trigger-Secret: {t['secret']}   (shown once)\n"
    )


@triggers_app.command("run")
def triggers_run(trigger_id: str) -> None:
    with _daemon().client() as c:
        r = c.post(f"/v1/triggers/{trigger_id}/run")
    if r.status_code >= 400:
        _err.print(r.text)
        raise typer.Exit(1)
    sys.stdout.write(f"started session {r.json()['session_id']}\n")


@triggers_app.command("delete")
def triggers_delete(trigger_id: str) -> None:
    with _daemon().client() as c:
        r = c.delete(f"/v1/triggers/{trigger_id}")
    sys.stdout.write("deleted\n" if r.status_code == 200 else r.text + "\n")


auth_app = typer.Typer(help="Store model keys and the Praxis platform login.", no_args_is_help=True)
app.add_typer(auth_app, name="auth")


def _credentials():
    from praxis.runtime.cli.credentials import Credentials
    from praxis.runtime.config import runtime_home

    return Credentials(runtime_home())


@auth_app.command("login")
def auth_login(
    provider: Annotated[
        str, typer.Option("--provider", help="openai | anthropic | tavily | platform")
    ] = "openai",
    url: Annotated[
        str | None, typer.Option("--url", help="platform URL (for --provider platform)")
    ] = None,
    key_stdin: Annotated[bool, typer.Option("--key-stdin", help="read the key from stdin")] = False,
) -> None:
    """Save a key (asked for without echo, or read from stdin). It is encrypted for this user."""
    if key_stdin:
        key = sys.stdin.readline().strip()
    else:
        import getpass

        key = getpass.getpass(f"{provider} key: ").strip()
    if not key:
        _err.print("no key given")
        raise typer.Exit(1)
    extra = {"url": url} if url else {}
    _credentials().set(provider, key, **extra)
    sys.stdout.write(f"saved the {provider} key\n")


@auth_app.command("logout")
def auth_logout(provider: Annotated[str | None, typer.Option("--provider")] = None) -> None:
    """Forget one stored key, or all of them."""
    found = _credentials().remove(provider)
    sys.stdout.write(("removed" if found else "nothing stored") + "\n")


@auth_app.command("status")
def auth_status(as_json: Annotated[bool, typer.Option("--json")] = False) -> None:
    """Which keys are stored and which come from the environment (never the keys themselves)."""
    import os as _os

    from praxis.runtime.cli.credentials import FILLED, PROVIDER_ENV, Credentials

    stored = _credentials().load()
    rows = {}
    for name, var in PROVIDER_ENV.items():
        from_env = _os.environ.get(var) and var not in FILLED
        source = "environment" if from_env else ("stored" if name in stored else None)
        value = _os.environ.get(var) or (stored.get(name) or {}).get("key", "")
        rows[name] = {
            "source": source,
            "hint": Credentials.mask(value) if value else None,
            "env": var,
        }
    if as_json:
        sys.stdout.write(json.dumps(rows, indent=1) + "\n")
        return
    for name, row in rows.items():
        state = f"{row['source']} ({row['hint']})" if row["source"] else "not set"
        sys.stdout.write(f"{name:<10} {state}\n")


@app.command("setup-token")
def setup_token() -> None:
    """Create a long-lived token for the local daemon / HTTP server (printed once)."""
    import secrets as _secrets

    token = _secrets.token_urlsafe(32)
    _credentials().set("server_token", token)
    sys.stdout.write(
        f"{token}\nSet it as the server's token: PRAXIS_CODE_SERVER_TOKEN=<token> and "
        'server.auth_token_env = "PRAXIS_CODE_SERVER_TOKEN". It will not be shown again.\n'
    )


def main(argv: list[str] | None = None) -> None:
    # Windows pipes default to a legacy code page; agent output is full Unicode.
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")
    with contextlib.suppress(Exception):
        _credentials().export_env()
    app(args=argv, prog_name="praxis code")


if __name__ == "__main__":
    main()
