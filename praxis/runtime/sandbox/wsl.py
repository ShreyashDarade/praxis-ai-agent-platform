# ruff: noqa: E501  (the embedded VM setup script keeps its natural line lengths)
"""Runs agent commands inside the praxis-sandbox WSL2 VM, fenced by bubblewrap.

The VM is a Hyper-V utility VM (WSL2) with its own Linux kernel; Windows folders reach it
over Plan 9 (/mnt/c/...). Inside, each command runs under bubblewrap:

  * the root filesystem read-only, /mnt (every Windows drive) hidden, and only the
    workspace (plus additional_dirs) bound back, writable;
  * new user, PID, IPC and UTS namespaces, all capabilities dropped, running as uid 1000;
  * secret files in the workspace (.env, keys, credential files) replaced by /dev/null;
  * a clean environment: nothing from Windows (WSL passes no variables unless asked);
  * network by mode: "none" (a new, empty network namespace), "proxy" (only through the
    VM's egress proxy, which allows listed domains and refuses private addresses; an
    iptables rule stops the sandbox user from going around it), or "full".
"""

from __future__ import annotations

import fnmatch
import shlex
import subprocess
from pathlib import Path

PROXY_PORT = 8888
SANDBOX_UID = 1000
SECRET_GLOBS = (
    ".env",
    ".env.*",
    "*.pem",
    "*.key",
    "id_rsa*",
    "id_ed25519*",
    "*.pfx",
    "*.p12",
    "credentials*.json",
    "secrets*.json",
    "*.kdbx",
    ".npmrc",
    ".pypirc",
    ".netrc",
)
PRIVATE_NETS = (
    "10.0.0.0/8",
    "172.16.0.0/12",
    "192.168.0.0/16",
    "169.254.0.0/16",
    "127.0.0.0/8",
    "100.64.0.0/10",
)


def to_wsl_path(path: Path) -> str:
    resolved = Path(path).resolve()
    drive = resolved.drive.rstrip(":").lower()
    rest = resolved.as_posix().split(":", 1)[-1]
    return f"/mnt/{drive}{rest}"


def secret_files(root: Path, extra: list[str], limit: int = 200) -> list[Path]:
    patterns = (*SECRET_GLOBS, *extra)
    found: list[Path] = []
    for path in root.rglob("*"):
        if len(found) >= limit:
            break
        if any(part in (".git", "node_modules", ".venv", "__pycache__") for part in path.parts):
            continue
        if path.is_file() and any(fnmatch.fnmatch(path.name, p) for p in patterns):
            found.append(path)
    return found


def setup_script(allowed_domains: list[str]) -> str:
    """Idempotent VM setup: tools, the sandbox user, the egress proxy and its firewall."""
    filters = (
        "\n".join(
            f"^(.*\\.)?{d.strip().lstrip('.').replace('.', '[.]')}$"
            for d in allowed_domains
            if d.strip()
        )
        or "^$"
    )
    rules = "\n".join(f"iptables -A PRAXIS_OUT -d {net} -j REJECT" for net in PRIVATE_NETS)
    return f"""set -e
# Absolute paths: WSL may append the Windows PATH, which must not satisfy these checks.
[ -x /usr/bin/bwrap ] || apk add --no-cache bubblewrap >/dev/null
[ -x /usr/bin/tinyproxy ] || apk add --no-cache tinyproxy >/dev/null
[ -x /sbin/iptables ] || [ -x /usr/sbin/iptables ] || apk add --no-cache iptables >/dev/null
[ -x /usr/bin/curl ] || apk add --no-cache curl ca-certificates >/dev/null
# No Windows interop in the sandbox VM: no Windows PATH, no launching .exe files from Linux.
if ! grep -q '^enabled=false' /etc/wsl.conf 2>/dev/null; then
  printf '[interop]\nenabled=false\nappendWindowsPath=false\n[automount]\noptions=metadata\n' > /etc/wsl.conf
  touch /etc/praxis/restart-needed
fi
id sandbox >/dev/null 2>&1 || adduser -D -u {SANDBOX_UID} sandbox
mkdir -p /etc/praxis
cat > /etc/praxis/filter <<'F'
{filters}
F
cat > /etc/praxis/tinyproxy.conf <<'C'
User tinyproxy
Group tinyproxy
Listen 127.0.0.1
Port {PROXY_PORT}
Timeout 120
MaxClients 50
Filter "/etc/praxis/filter"
FilterType ere
FilterDefaultDeny Yes
FilterURLs Off
ConnectPort 443
ConnectPort 80
LogLevel Warning
C
: > /etc/praxis/empty && chmod 444 /etc/praxis/empty
# The proxy itself may not reach private addresses (SSRF guard)...
iptables -N PRAXIS_OUT 2>/dev/null || iptables -F PRAXIS_OUT
iptables -C OUTPUT -m owner --uid-owner tinyproxy -j PRAXIS_OUT 2>/dev/null || iptables -A OUTPUT -m owner --uid-owner tinyproxy -j PRAXIS_OUT
# its replies to sandboxed clients leave from the listening port over loopback: allow those only
iptables -A PRAXIS_OUT -o lo -p tcp --sport {PROXY_PORT} -j ACCEPT
iptables -A PRAXIS_OUT -p udp --dport 53 -j ACCEPT
iptables -A PRAXIS_OUT -p tcp --dport 53 -j ACCEPT
{rules}
# ...and the sandbox user may only talk to the proxy (and DNS), nothing else.
iptables -N PRAXIS_SANDBOX 2>/dev/null || iptables -F PRAXIS_SANDBOX
iptables -C OUTPUT -m owner --uid-owner {SANDBOX_UID} -j PRAXIS_SANDBOX 2>/dev/null || iptables -A OUTPUT -m owner --uid-owner {SANDBOX_UID} -j PRAXIS_SANDBOX
iptables -A PRAXIS_SANDBOX -o lo -p tcp --dport {PROXY_PORT} -j ACCEPT
iptables -A PRAXIS_SANDBOX -p udp --dport 53 -j ACCEPT
iptables -A PRAXIS_SANDBOX -j REJECT
echo ready
"""


def ensure_ready(distro: str, allowed_domains: list[str], timeout: float = 300) -> str:
    """Installs the tools and writes /etc/praxis/setup.sh, which every command re-runs."""
    install = (
        "mkdir -p /etc/praxis && cat > /etc/praxis/setup.sh <<'PRAXIS_SETUP'\n"
        + setup_script(allowed_domains)
        + "\nPRAXIS_SETUP\nsh /etc/praxis/setup.sh"
    )
    result = subprocess.run(
        ["wsl.exe", "-d", distro, "-u", "root", "-e", "sh", "-c", install],
        capture_output=True,
        timeout=timeout,
    )
    out = (result.stdout + result.stderr).decode("utf-8", errors="replace")
    if result.returncode != 0 or "ready" not in out:
        raise RuntimeError(f"sandbox setup failed in {distro}: {out[-800:]}")
    return out


def build_argv(
    command: str,
    cwd: Path,
    *,
    distro: str,
    network: str,
    extra_dirs: list[Path],
    mask_globs: list[str],
) -> list[str]:
    """wsl.exe argv that runs one shell command fenced by bubblewrap inside the VM."""
    work = to_wsl_path(cwd)
    args = [
        "bwrap",
        "--ro-bind",
        "/",
        "/",
        "--tmpfs",
        "/mnt",
        "--dev",
        "/dev",
        "--proc",
        "/proc",
        "--tmpfs",
        "/tmp",
        "--tmpfs",
        "/root",
        "--bind",
        work,
        work,
    ]
    for d in extra_dirs:
        p = to_wsl_path(d)
        args += ["--bind", p, p]
    for secret in secret_files(cwd, mask_globs):
        args += ["--ro-bind", "/etc/praxis/empty", to_wsl_path(secret)]
    args += [
        "--unshare-user",
        "--uid",
        str(SANDBOX_UID),
        "--gid",
        str(SANDBOX_UID),
        "--unshare-pid",
        "--unshare-ipc",
        "--unshare-uts",
        "--hostname",
        "praxis-sandbox",
        "--cap-drop",
        "ALL",
        "--die-with-parent",
        "--new-session",
        "--clearenv",
        "--setenv",
        "HOME",
        "/tmp",
        "--setenv",
        "PATH",
        "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
        "--setenv",
        "PRAXIS_SANDBOX",
        "1",
        "--chdir",
        work,
    ]
    if network == "none":
        args.append("--unshare-net")
    elif network == "proxy":
        proxy = f"http://127.0.0.1:{PROXY_PORT}"
        for var in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
            args += ["--setenv", var, proxy]
    args += ["sh", "-c", command]
    fenced = " ".join(shlex.quote(a) for a in args)
    # One VM session per command: as root, re-apply the firewall and (for proxy mode) start
    # the egress proxy for the life of this session, then drop to the sandbox user, whose
    # uid the iptables rules key on. WSL stops an idle VM, so nothing may rely on state
    # left over from an earlier session.
    prelude = "sh /etc/praxis/setup.sh >/dev/null 2>&1 || exit 97; "
    if network == "proxy":
        prelude += (
            "(tinyproxy -d -c /etc/praxis/tinyproxy.conf >/dev/null 2>&1 &); "
            "i=0; while [ $i -lt 30 ] && ! nc -z 127.0.0.1 "
            + str(PROXY_PORT)
            + " 2>/dev/null; do i=$((i+1)); sleep 0.1; done; "
        )
    inner = prelude + "su -s /bin/sh sandbox -c " + shlex.quote(fenced)
    # -e: exec directly (with "--" WSL would pass the line through a shell first and expand it).
    return ["wsl.exe", "-d", distro, "-u", "root", "-e", "sh", "-c", inner]
