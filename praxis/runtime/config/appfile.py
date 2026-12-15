"""The app settings layer (<home>/settings.app.toml): what the Settings page changes.

Only a short allow-list of keys may be written here, so the page can switch tools on or
pick a model but can never loosen permissions, hooks or policy.
"""

from __future__ import annotations

import json
import tomllib
from pathlib import Path
from typing import Any

from praxis.runtime.kernel.errors import ConfigError

EDITABLE: dict[str, set[str]] = {
    "model": {"provider", "name", "base_url", "effort", "reasoning_effort", "max_budget_usd",
              "price_input_per_mtok", "price_output_per_mtok", "fast_model",
              "region", "project_id"},
    "tools.computer": {"enabled", "max_side"},
    "tools.android": {"enabled", "adb_path"},
    "tools.browser": {"enabled", "headless"},
    "tools.remote": {"hosts", "known_hosts_file", "timeout_seconds"},
    "tools.chrome": {"enabled", "blocked_hosts", "timeout_seconds"},
}  # fmt: skip


def path(home: str | Path) -> Path:
    return Path(home) / "settings.app.toml"


def read(home: str | Path) -> dict[str, Any]:
    try:
        with path(home).open("rb") as handle:
            return tomllib.load(handle)
    except FileNotFoundError:
        return {}
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{path(home)} is not valid TOML: {exc}") from exc


def merge_patch(current: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    """Applies {"model": {...}, "tools": {"computer": {...}}}; None removes a key."""
    out = json.loads(json.dumps(current))
    for section, keys in EDITABLE.items():
        parts = section.split(".")
        src: Any = patch
        for part in parts:
            src = src.get(part) if isinstance(src, dict) else None
        if src is None:
            continue
        if not isinstance(src, dict):
            raise ConfigError(f"{section} must be a table")
        unknown = set(src) - keys
        if unknown:
            raise ConfigError(f"{section}: {', '.join(sorted(unknown))} cannot be changed here")
        dst = out
        for part in parts:
            dst = dst.setdefault(part, {})
        for key, value in src.items():
            if value is None:
                dst.pop(key, None)
            else:
                dst[key] = value
    allowed_tops = {s.split(".")[0] for s in EDITABLE}
    extra = set(patch) - allowed_tops
    for top, value in patch.items():
        nested = {s.split(".", 1)[1] for s in EDITABLE if s.startswith(top + ".")}
        if nested and isinstance(value, dict):
            extra |= {f"{top}.{k}" for k in set(value) - nested}
    if extra:
        raise ConfigError(f"{', '.join(sorted(extra))} cannot be changed here")
    return out


def _value(v: Any) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int | float):
        return repr(v)
    if isinstance(v, str):
        return json.dumps(v)  # a JSON string is a valid TOML basic string
    if isinstance(v, list):
        return "[" + ", ".join(_value(x) for x in v) + "]"
    raise ConfigError(f"cannot write {type(v).__name__} to settings")


def dumps(data: dict[str, Any], prefix: str = "") -> str:
    scalars = [(k, v) for k, v in data.items() if not isinstance(v, dict)]
    tables = [(k, v) for k, v in data.items() if isinstance(v, dict)]
    lines = [
        f"{json.dumps(k) if not k.replace('_', '').replace('-', '').isalnum() else k} = {_value(v)}"
        for k, v in scalars
    ]
    out = ""
    if prefix and (scalars or not tables):
        out += f"[{prefix}]\n"
    if lines:
        out += "\n".join(lines) + "\n\n"
    for key, value in tables:
        name = key if key.replace("_", "").replace("-", "").isalnum() else json.dumps(key)
        out += dumps(value, f"{prefix}.{name}" if prefix else name)
    return out


def write(home: str | Path, data: dict[str, Any]) -> Path:
    target = path(home)
    target.parent.mkdir(parents=True, exist_ok=True)
    text = "# Written by the Praxis Settings page.\n\n" + dumps(data)
    tomllib.loads(text)  # never write a file the loader cannot read
    tmp = target.with_suffix(".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(target)
    return target
