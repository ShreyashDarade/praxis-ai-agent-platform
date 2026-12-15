"""Connect Chrome and Edge to Praxis: register the native messaging host for this user.

Writes, under <home>/browser:
    praxis-native-host.cmd   starts this Python with the native host module
    ai.praxis.browser.json   the host manifest, allowing only the Praxis extension's ID
    extension/               a copy of the extension to load (chrome://extensions > Load unpacked)

and points HKCU\\Software\\<browser>\\NativeMessagingHosts\\ai.praxis.browser at the manifest
for Chrome, Chrome for Testing, Chromium, Edge and Brave. Nothing needs administrator rights.
"""

from __future__ import annotations

import base64
import hashlib
import json
import shutil
import sys
from pathlib import Path
from typing import Any

from praxis.runtime.browser.bridge import bridge_dir, bridge_key

HOST_NAME = "ai.praxis.browser"
EXTENSION_SRC = Path(__file__).parent / "extension"
BROWSERS = {
    "Chrome": r"Software\Google\Chrome",
    "Chrome for Testing": r"Software\Google\Chrome for Testing",
    "Chromium": r"Software\Chromium",
    "Edge": r"Software\Microsoft\Edge",
    "Brave": r"Software\BraveSoftware\Brave-Browser",
}


def extension_id() -> str:
    manifest = json.loads((EXTENSION_SRC / "manifest.json").read_text(encoding="utf-8"))
    der = base64.b64decode(manifest["key"])
    return "".join(chr(ord("a") + int(c, 16)) for c in hashlib.sha256(der).hexdigest()[:32])


def _package_root() -> Path:
    import praxis

    return Path(praxis.__file__).resolve().parent.parent


def _python() -> str:
    exe = Path(sys.executable)
    windowless = exe.with_name("python.exe")  # never pythonw: the host needs real stdio
    return str(windowless if windowless.is_file() else exe)


def install(home: str | Path) -> dict[str, Any]:
    home = Path(home).resolve()
    folder = bridge_dir(home)
    folder.mkdir(parents=True, exist_ok=True)
    bridge_key(home)  # the host and Praxis share it

    launcher = folder / "praxis-native-host.cmd"
    launcher.write_text(
        "@echo off\r\n"
        f'set "PRAXIS_CODE_HOME={home}"\r\n'
        f'set "PYTHONPATH={_package_root()}"\r\n'
        "set PYTHONIOENCODING=utf-8\r\n"
        "set PYTHONNOUSERSITE=1\r\n"
        f'"{_python()}" -s -u -m praxis.runtime.browser.native_host %*\r\n',
        encoding="utf-8",
    )
    ext_id = extension_id()
    manifest = folder / f"{HOST_NAME}.json"
    manifest.write_text(
        json.dumps(
            {
                "name": HOST_NAME,
                "description": "Praxis browser bridge",
                "path": str(launcher),
                "type": "stdio",
                "allowed_origins": [f"chrome-extension://{ext_id}/"],
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    ext_copy = folder / "extension"
    if ext_copy.exists():
        shutil.rmtree(ext_copy)
    shutil.copytree(EXTENSION_SRC, ext_copy)

    registered = []
    if sys.platform == "win32":
        import winreg

        for name, base in BROWSERS.items():
            with winreg.CreateKey(
                winreg.HKEY_CURRENT_USER, rf"{base}\NativeMessagingHosts\{HOST_NAME}"
            ) as key:
                winreg.SetValueEx(key, "", 0, winreg.REG_SZ, str(manifest))
            registered.append(name)
    return {
        "extension_id": ext_id,
        "extension_folder": str(ext_copy),
        "manifest": str(manifest),
        "registered": registered,
    }


def status(home: str | Path) -> dict[str, Any]:
    folder = bridge_dir(Path(home).resolve())
    manifest = folder / f"{HOST_NAME}.json"
    registered = []
    if sys.platform == "win32":
        import winreg

        for name, base in BROWSERS.items():
            try:
                with winreg.OpenKey(
                    winreg.HKEY_CURRENT_USER, rf"{base}\NativeMessagingHosts\{HOST_NAME}"
                ) as key:
                    if Path(winreg.QueryValueEx(key, "")[0]) == manifest:
                        registered.append(name)
            except OSError:
                continue
    return {
        "installed": manifest.is_file() and bool(registered),
        "registered": registered,
        "extension_id": extension_id(),
        "extension_folder": str(folder / "extension"),
    }


def uninstall(home: str | Path) -> list[str]:
    removed = []
    if sys.platform == "win32":
        import winreg

        for name, base in BROWSERS.items():
            try:
                winreg.DeleteKey(
                    winreg.HKEY_CURRENT_USER, rf"{base}\NativeMessagingHosts\{HOST_NAME}"
                )
                removed.append(name)
            except OSError:
                continue
    return removed
