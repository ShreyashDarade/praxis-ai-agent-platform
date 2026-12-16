"""Local credentials: model provider keys and the Praxis platform login.

Stored in <home>/credentials.bin. On Windows the file is encrypted with DPAPI for the
current user (only this Windows account can read it); elsewhere it is a JSON file
readable only by its owner. Keys are never printed: `auth status` shows the last four
characters. At startup, a stored key fills its environment variable when that is unset.
"""

from __future__ import annotations

import contextlib
import json
import os
import sys
from pathlib import Path
from typing import Any

FILLED: set[str] = set()  # variables this process filled from stored keys
OVERRIDDEN: dict[str, str] = {}  # the person's own value of a variable a saved key replaced

PROVIDER_ENV = {
    "openai": "OPENAI_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
    "tavily": "PRAXIS_TAVILY_API_KEY",
    "platform": "PRAXIS_PLATFORM_API_KEY",
    "aws_access_key_id": "AWS_ACCESS_KEY_ID",  # Claude on Bedrock
    "aws_secret_access_key": "AWS_SECRET_ACCESS_KEY",
    "google_application_credentials": "GOOGLE_APPLICATION_CREDENTIALS",  # Vertex: key file path
}


def _dpapi(data: bytes, protect: bool) -> bytes:
    import ctypes
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    buf = ctypes.create_string_buffer(data, len(data))
    src = Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    out = Blob()
    crypt32 = ctypes.windll.crypt32
    fn = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    ok = fn(ctypes.byref(src), None, None, None, None, 0x1, ctypes.byref(out))  # UI_FORBIDDEN
    if not ok:
        raise OSError("DPAPI call failed")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(out.pbData)


class Credentials:
    def __init__(self, home: Path) -> None:
        self.path = Path(home) / "credentials.bin"

    def load(self) -> dict[str, Any]:
        try:
            raw = self.path.read_bytes()
        except OSError:
            return {}
        try:
            if sys.platform == "win32":
                raw = _dpapi(raw, protect=False)
            data = json.loads(raw.decode("utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:  # noqa: BLE001 - unreadable (another user / corrupted): start empty
            return {}

    def save(self, data: dict[str, Any]) -> None:
        raw = json.dumps(data).encode("utf-8")
        if sys.platform == "win32":
            raw = _dpapi(raw, protect=True)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_bytes(raw)
        with contextlib.suppress(OSError):
            os.chmod(tmp, 0o600)
        tmp.replace(self.path)

    def set(self, name: str, value: str, **extra: Any) -> None:
        data = self.load()
        data[name] = {"key": value, **extra}
        self.save(data)

    def remove(self, name: str | None = None) -> bool:
        data = self.load()
        if name is None:
            self.path.unlink(missing_ok=True)
            return bool(data)
        found = data.pop(name, None) is not None
        self.save(data)
        return found

    def export_env(self, env: dict[str, str] | None = None) -> list[str]:
        """Fills unset provider environment variables from stored keys."""
        env = os.environ if env is None else env
        filled = []
        for name, entry in self.load().items():
            var = PROVIDER_ENV.get(name)
            if var and not env.get(var) and entry.get("key"):
                env[var] = entry["key"]
                filled.append(var)
                FILLED.add(var)
        return filled

    @staticmethod
    def mask(value: str) -> str:
        return "…" + value[-4:] if len(value) > 8 else "set"
