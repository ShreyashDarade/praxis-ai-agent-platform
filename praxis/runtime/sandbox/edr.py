"""EDR sensors in the sandbox VM: signature-verified install, supervised run, collected events.

Mirrors how an enterprise admits a detection sensor into an isolated VM:

  1. trust    an administrator imports the vendor's public key into Praxis's own GnuPG home
              (<home>/edr/gnupg); fingerprints can later be revoked (revoked.txt);
  2. install  a sensor bundle (.tar.gz) is accepted only with a valid detached signature from
              a trusted, unrevoked key; it is unpacked into the VM under /opt/praxis-edr/<name>;
  3. run      the sensor runs inside the VM as a supervised process held by Praxis (so the VM
              stays up while it runs); each JSON line it prints is an event, appended to
              <home>/edr/events.jsonl and handed to a listener (audit, alerts, the UI).

Falco (falcosecurity, eBPF runtime detection) works as a real sensor: its static release
tarballs are signed with the falcosecurity packages key.
"""

from __future__ import annotations

import contextlib
import json
import re
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from praxis.runtime.sandbox.wsl import to_wsl_path

_NAME = re.compile(r"^[a-z][a-z0-9_-]{1,40}$")


def gpg_path(path: Path) -> str:
    """Git for Windows ships an MSYS gpg, which wants /c/Users/... paths."""
    resolved = Path(path).resolve()
    if resolved.drive and resolved.drive.endswith(":"):
        return "/" + resolved.drive[0].lower() + resolved.as_posix()[2:]
    return resolved.as_posix()


class EdrError(RuntimeError):
    pass


class EdrManager:
    def __init__(self, home: Path, distro: str = "praxis-sandbox") -> None:
        self.root = Path(home) / "edr"
        self.root.mkdir(parents=True, exist_ok=True)
        self.distro = distro
        # Praxis's own GnuPG home: trusted sensor keys never touch the user's keyring.
        self.gnupg = self.root / "gnupg"
        self.gnupg.mkdir(exist_ok=True)
        self.revoked_file = self.root / "revoked.txt"
        self.registry = self.root / "sensors.json"
        self.events_file = self.root / "events.jsonl"
        self.running: dict[str, dict[str, Any]] = {}
        self.listener: Callable[[str, dict[str, Any]], None] | None = None

    # -- keys -------------------------------------------------------------------- #

    def _gpg(self, *args: str, input_bytes: bytes | None = None) -> subprocess.CompletedProcess:
        return subprocess.run(
            # --no-autostart: importing and verifying need no agent (and its socket path can
            # exceed Unix limits in deep folders).
            [
                "gpg",
                "--batch",
                "--no-autostart",
                "--homedir",
                gpg_path(self.gnupg),
                "--trust-model",
                "always",
                *args,
            ],
            input=input_bytes,
            capture_output=True,
            timeout=120,
        )

    def trust(self, key_file: Path) -> list[str]:
        result = self._gpg(
            "--import-options",
            "import-show",
            "--with-colons",
            "--import",
            input_bytes=Path(key_file).read_bytes(),
        )
        out = (result.stdout + result.stderr).decode(errors="replace")
        fprs = sorted(set(re.findall(r"^fpr:+([0-9A-F]{40}):", out, re.M)))
        # gpg exits 2 for "no agent" even when the import worked: judge by what was imported.
        if not fprs or not re.search(r"(imported|unchanged): +[1-9]", out):
            raise EdrError(f"could not import the key (gpg exit {result.returncode}): {out[-900:]}")
        return fprs

    def trusted(self) -> list[str]:
        result = self._gpg("--with-colons", "--list-keys")
        return re.findall(r"^fpr:+([0-9A-F]{40}):", result.stdout.decode(errors="replace"), re.M)

    def revoked(self) -> set[str]:
        try:
            return {
                line.strip().upper()
                for line in self.revoked_file.read_text().splitlines()
                if line.strip()
            }
        except OSError:
            return set()

    def revoke(self, fingerprint: str) -> None:
        with self.revoked_file.open("a", encoding="utf-8") as fh:
            fh.write(fingerprint.strip().upper() + "\n")

    def verify(self, bundle: Path, signature: Path) -> str:
        """The signing key's fingerprint, if the signature is valid, trusted and unrevoked."""
        if not self.trusted():
            raise EdrError("no trusted keys yet: trust the vendor's key first")
        # Forward slashes: Git's gpg (MSYS) misreads Windows backslash paths.
        result = self._gpg("--status-fd", "1", "--verify", gpg_path(signature), gpg_path(bundle))
        status = result.stdout.decode(errors="replace")
        good = re.search(r"\[GNUPG:\] VALIDSIG ([0-9A-F]{40}) .* ([0-9A-F]{40})$", status, re.M)
        if result.returncode != 0 or not good:
            raise EdrError("the bundle's signature is not valid for any trusted key")
        signer, primary = good.group(1), good.group(2)
        revoked = self.revoked()
        if signer in revoked or primary in revoked:
            raise EdrError(f"the signing key {primary} has been revoked")
        return primary

    # -- sensors ----------------------------------------------------------------- #

    def sensors(self) -> dict[str, dict[str, Any]]:
        try:
            return json.loads(self.registry.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _save(self, data: dict[str, dict[str, Any]]) -> None:
        self.registry.write_text(json.dumps(data, indent=1), encoding="utf-8")

    def _vm(self, script: str, timeout: float = 300) -> str:
        result = subprocess.run(
            ["wsl.exe", "-d", self.distro, "-u", "root", "-e", "sh", "-c", script],
            capture_output=True,
            timeout=timeout,
        )
        out = (result.stdout + result.stderr).decode("utf-8", errors="replace")
        if result.returncode != 0:
            raise EdrError(f"VM step failed: {out[-400:]}")
        return out

    def install(
        self,
        name: str,
        bundle: Path,
        signature: Path,
        command: str,
        files: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Verifies and unpacks a sensor; `files` are the site's own config (rules, settings),
        written to /opt/praxis-edr/<name>/praxis/ next to the signed bundle."""
        if not _NAME.match(name):
            raise EdrError("sensor names are lowercase letters, digits, - and _")
        fingerprint = self.verify(bundle, signature)
        dest = f"/opt/praxis-edr/{name}"
        self._vm(
            f"rm -rf {dest} && mkdir -p {dest}/praxis && tar xzf '{to_wsl_path(bundle)}' -C {dest} "
            f"&& chmod -R go-w {dest}"
        )
        import base64

        for rel, text in (files or {}).items():
            if "/" in rel or "\\" in rel or rel.startswith("."):
                raise EdrError(f"config file names must be plain: {rel}")
            payload = base64.b64encode(text.encode()).decode()
            self._vm(f"echo {payload} | base64 -d > {dest}/praxis/{rel}")
        data = self.sensors()
        data[name] = {
            "name": name,
            "fingerprint": fingerprint,
            "command": command,
            "path": dest,
            "bundle": bundle.name,
            "installed": time.strftime("%Y-%m-%dT%H:%M:%S"),
        }
        self._save(data)
        return data[name]

    def remove(self, name: str) -> None:
        self.stop(name)
        self._vm(f"rm -rf /opt/praxis-edr/{name}")
        data = self.sensors()
        data.pop(name, None)
        self._save(data)

    def start(self, name: str) -> dict[str, Any]:
        sensor = self.sensors().get(name)
        if sensor is None:
            raise EdrError(f"no sensor '{name}'")
        if sensor["fingerprint"] in self.revoked():
            raise EdrError("the sensor's signing key has been revoked; it will not start")
        if name in self.running and self.running[name]["process"].poll() is None:
            return self.status()[name]
        process = subprocess.Popen(
            [
                "wsl.exe",
                "-d",
                self.distro,
                "-u",
                "root",
                "-e",
                "sh",
                "-c",
                f"cd {sensor['path']} && exec {sensor['command']}",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            stdin=subprocess.DEVNULL,
        )
        state = {"process": process, "events": 0, "started": time.time(), "stderr": []}
        self.running[name] = state
        threading.Thread(target=self._pump, args=(name, state), daemon=True).start()
        threading.Thread(target=self._pump_err, args=(state,), daemon=True).start()
        return self.status()[name]

    def _pump(self, name: str, state: dict[str, Any]) -> None:
        for raw in state["process"].stdout:
            line = raw.decode("utf-8", errors="replace").strip()
            if not line.startswith("{"):
                continue
            try:
                event = json.loads(line)
            except ValueError:
                continue
            state["events"] += 1
            row = {"sensor": name, "at": time.time(), "event": event}
            with self.events_file.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(row) + "\n")
            if self.listener is not None:
                with contextlib.suppress(Exception):  # a listener must not stop collection
                    self.listener(name, event)

    @staticmethod
    def _pump_err(state: dict[str, Any]) -> None:
        for raw in state["process"].stderr:
            state["stderr"] = (state["stderr"] + [raw.decode("utf-8", errors="replace").rstrip()])[
                -30:
            ]

    def stop(self, name: str) -> bool:
        state = self.running.pop(name, None)
        if state is None:
            return False
        process = state["process"]
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
        return True

    def status(self) -> dict[str, dict[str, Any]]:
        out = {}
        for name, sensor in self.sensors().items():
            state = self.running.get(name)
            alive = bool(state and state["process"].poll() is None)
            out[name] = {
                **sensor,
                "running": alive,
                "events": state["events"] if state else 0,
                "log": state["stderr"][-5:] if state else [],
            }
        return out

    def events(self, limit: int = 100) -> list[dict[str, Any]]:
        try:
            lines = self.events_file.read_text(encoding="utf-8").splitlines()[-limit:]
        except OSError:
            return []
        return [json.loads(line) for line in lines if line.strip()]
