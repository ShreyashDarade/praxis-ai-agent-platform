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
import json
import sys
from dataclasses import dataclass, field
from enum import Enum
from typing import Annotated, Any

import typer
from rich.console import Console

from praxis.runtime.config import load_settings
from praxis.runtime.kernel.errors import RuntimeFault


class Mode(str, Enum):
    default = "default"
    accept_edits = "accept_edits"
    plan = "plan"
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
        str | None, typer.Option("-p", "--print", help="run one prompt non-interactively")
    ] = None,
    output_format: Annotated[OutputFormat, typer.Option("--output-format")] = OutputFormat.text,
    resume: Annotated[
        str | None, typer.Option("--resume", metavar="SESSION_ID", help="continue a saved session")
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
    ctx.obj = Options(cwd, mode, model, provider, allow or [], deny or [], set_ or [])
    if ctx.invoked_subcommand is not None:
        return

    async def main() -> int:
        from praxis.runtime.agent import build_agent

        loaded = load_settings(ctx.obj.cwd, overrides=overrides_from(ctx.obj))
        agent = await build_agent(
            loaded.settings, ctx.obj.cwd, resume=bool(resume), session_id=resume
        )
        agent.session.services["config_sources"] = loaded.sources
        if prompt is not None:
            from praxis.runtime.cli.headless import run_headless

            return await run_headless(agent, prompt, output_format.value)
        from praxis.runtime.cli.repl import run_repl

        await run_repl(agent)
        return 0

    _run(main)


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


def main(argv: list[str] | None = None) -> None:
    app(args=argv, prog_name="praxis code")


if __name__ == "__main__":
    main()
