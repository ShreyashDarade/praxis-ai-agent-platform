"""SSH remotes: run commands on, and copy files to or from, named hosts.

Hosts are declared in config, never invented by the model:

    [tools.remote.hosts.build-box]
    host = "10.0.0.12"
    user = "deploy"
    identity_file = "~/.ssh/id_ed25519"

Uses the system OpenSSH client (ssh / scp) with BatchMode, so it never prompts for a
password and only key or agent authentication works.
"""

from __future__ import annotations

import asyncio
import shlex
import shutil
from pathlib import Path
from typing import Any

from praxis.runtime.kernel.errors import ToolError
from praxis.runtime.kernel.types import ToolOutput
from praxis.runtime.tools.base import Category, Tool, ToolContext, register_tool

MAX_OUTPUT = 30_000


def _common(host_cfg, port_flag: str, known_hosts: str | None = None) -> list[str]:
    opts = [
        "-o", "BatchMode=yes",
        "-o", "ConnectTimeout=10",
        "-o", "LogLevel=ERROR",
        "-o", "StrictHostKeyChecking=accept-new",
        port_flag, str(host_cfg.port),
    ]  # fmt: skip
    if known_hosts:
        opts += ["-o", f"UserKnownHostsFile={Path(known_hosts).expanduser()}"]
    if host_cfg.identity_file:
        opts += ["-i", str(Path(host_cfg.identity_file).expanduser())]
    return opts


def _dest(host_cfg) -> str:
    return f"{host_cfg.user}@{host_cfg.host}" if host_cfg.user else host_cfg.host


@register_tool
class RemoteExec(Tool):
    name = "remote_exec"
    category = Category.EXEC
    description = (
        "Work on a configured SSH host. Actions: hosts (list them), run(host, command), "
        "upload(host, local, remote), download(host, remote, local)."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["hosts", "run", "upload", "download"]},
            "host": {"type": "string"},
            "command": {"type": "string"},
            "local": {"type": "string"},
            "remote": {"type": "string"},
        },
        "required": ["action"],
    }

    def match_target(self, args: dict[str, Any]) -> str:
        detail = args.get("command") or args.get("remote") or ""
        return f"{args.get('host', '')}: {detail}".strip(": ")

    def paths(self, args: dict[str, Any]) -> list[str]:
        return [str(args["local"])] if args.get("local") else []

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolOutput:
        cfg = ctx.settings.tools.remote
        action = args["action"]
        if action == "hosts":
            return ToolOutput(
                "\n".join(f"{name}: {_dest(h)}:{h.port}" for name, h in cfg.hosts.items())
                or "no hosts configured"
            )
        name = str(args.get("host", ""))
        host_cfg = cfg.hosts.get(name)
        if host_cfg is None:
            raise ToolError(f"unknown host {name!r}; configured: {', '.join(cfg.hosts) or 'none'}")
        if action == "run":
            command = str(args.get("command", ""))
            if not command:
                raise ToolError("run needs a command")
            argv = [
                self._bin("ssh"),
                *_common(host_cfg, "-p", cfg.known_hosts_file),
                _dest(host_cfg),
                command,
            ]
        elif action in ("upload", "download"):
            if not args.get("local") or not args.get("remote"):
                raise ToolError(f"{action} needs local and remote paths")
            local = str(ctx.resolve(str(args["local"])))
            remote = f"{_dest(host_cfg)}:{shlex.quote(str(args['remote']))}"
            pair = [local, remote] if action == "upload" else [remote, local]
            argv = [self._bin("scp"), *_common(host_cfg, "-P", cfg.known_hosts_file), "-q", *pair]
        else:
            raise ToolError(f"unknown action {action!r}")
        proc = await asyncio.create_subprocess_exec(
            *argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            stdin=asyncio.subprocess.DEVNULL,
        )  # fmt: skip
        try:
            out, err = await asyncio.wait_for(proc.communicate(), cfg.timeout_seconds)
        except TimeoutError:
            proc.kill()
            raise ToolError(f"no answer from {name} within {cfg.timeout_seconds}s") from None
        text = out.decode(errors="replace")
        errs = err.decode(errors="replace").strip()
        if proc.returncode == 255:
            raise ToolError(f"could not reach {name}: {errs or 'ssh failed'}")
        body = (text[-MAX_OUTPUT:] + (f"\n[stderr]\n{errs[-4000:]}" if errs else "")).strip()
        if action != "run":
            body = body or f"{action}ed"
        if proc.returncode:
            return ToolOutput(f"{body}\n[exit {proc.returncode}]", is_error=True)
        return ToolOutput(body or "(no output)")

    @staticmethod
    def _bin(name: str) -> str:
        found = shutil.which(name)
        if not found:
            raise ToolError(
                f"{name} is not installed (Windows: Settings > Optional features > OpenSSH Client)"
            )
        return found
