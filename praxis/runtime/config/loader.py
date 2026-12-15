"""Merges settings from six layers, lowest priority first:

    1. built-in defaults                      (the schema)
    2. user file          <home>/settings.toml
    3. project file       <cwd>/.praxis/settings.toml          (commit this)
    4. local file         <cwd>/.praxis/settings.local.toml    (gitignore this)
    5. environment        PRAXIS_CODE__SECTION__KEY=value
    6. command-line / SDK overrides
    7. managed policy     PRAXIS_MANAGED_SETTINGS, else %ProgramData%/Praxis/managed-settings.toml
                          (/etc/praxis/managed-settings.toml): an administrator's settings win
                          over everything, and its `[policy]` can lock rules, hooks and models

Scalars: the highest layer wins. Lists (permission rules, hooks, plugin and
marketplace lists, extra dirs) concatenate across layers, because a project
adding an allow-rule must not erase the user's deny-rules.

`LoadedSettings.sources` records which layer set each leaf, so `/config`
can answer "why is this value what it is".
"""

from __future__ import annotations

import json
import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from praxis.runtime.config.schema import Settings
from praxis.runtime.kernel.errors import ConfigError

ENV_PREFIX = "PRAXIS_CODE__"
HOME_ENV = "PRAXIS_CODE_HOME"


def runtime_home(env: dict[str, str] | None = None) -> Path:
    env = os.environ if env is None else env
    return Path(env.get(HOME_ENV) or Path.home() / ".praxis-code").expanduser()


@dataclass
class LoadedSettings:
    settings: Settings
    sources: dict[str, str] = field(default_factory=dict)  # "permissions.mode" -> "project"
    files: list[Path] = field(default_factory=list)  # files that existed and were read
    cwd: Path | None = None  # what load_settings was called with, so it can be reloaded
    overrides: dict[str, Any] | None = None


def _read_toml(path: Path) -> dict[str, Any]:
    try:
        with path.open("rb") as handle:
            return tomllib.load(handle)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{path}: invalid TOML: {exc}") from exc


def _merge(
    base: dict[str, Any], top: dict[str, Any], layer: str, sources: dict[str, str], prefix: str = ""
) -> dict[str, Any]:
    merged = dict(base)
    for key, value in top.items():
        path = f"{prefix}{key}"
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _merge(merged[key], value, layer, sources, f"{path}.")
        elif isinstance(value, list) and isinstance(merged.get(key), list):
            merged[key] = merged[key] + [v for v in value if v not in merged[key]]
            sources[path] = f"{sources.get(path, layer)}+{layer}"
        else:
            merged[key] = value
            if isinstance(value, dict):
                _mark(value, layer, sources, f"{path}.")
            else:
                sources[path] = layer
    return merged


def _mark(tree: dict[str, Any], layer: str, sources: dict[str, str], prefix: str) -> None:
    for key, value in tree.items():
        if isinstance(value, dict):
            _mark(value, layer, sources, f"{prefix}{key}.")
        else:
            sources[f"{prefix}{key}"] = layer


def _env_layer(env: dict[str, str]) -> dict[str, Any]:
    """`PRAXIS_CODE__PERMISSIONS__MODE=plan` -> {"permissions": {"mode": "plan"}}.

    Values are parsed as JSON when possible (so lists and numbers work) and
    fall back to plain strings.
    """
    tree: dict[str, Any] = {}
    for name, raw in env.items():
        if not name.startswith(ENV_PREFIX):
            continue
        parts = [p.lower() for p in name[len(ENV_PREFIX) :].split("__") if p]
        if not parts:
            continue
        try:
            value: Any = json.loads(raw)
        except json.JSONDecodeError:
            value = raw
        node = tree
        for part in parts[:-1]:
            node = node.setdefault(part, {})
        node[parts[-1]] = value
    return tree


def managed_settings_path(env: dict[str, str]) -> Path | None:
    if env.get("PRAXIS_MANAGED_SETTINGS"):
        return Path(env["PRAXIS_MANAGED_SETTINGS"])
    if os.name == "nt":
        base = env.get("ProgramData") or env.get("PROGRAMDATA") or "C:/ProgramData"
        return Path(base) / "Praxis" / "managed-settings.toml"
    return Path("/etc/praxis/managed-settings.toml")


def apply_managed(
    merged: dict[str, Any], managed: dict[str, Any], sources: dict[str, str]
) -> dict[str, Any]:
    """The administrator's layer: its policy may first drop what others configured."""
    policy = managed.get("policy", {})
    if policy.get("allow_managed_permission_rules_only"):
        perms = merged.setdefault("permissions", {})
        for key in ("allow", "ask"):
            perms[key] = []
    if policy.get("allow_managed_hooks_only"):
        hooks = merged.get("hooks", {})
        for key, value in list(hooks.items()):
            if isinstance(value, list):
                hooks[key] = []
    out = _merge(merged, managed, "managed", sources)
    if policy.get("disable_bypass_mode"):
        out.setdefault("permissions", {})["allow_bypass"] = False
        if out["permissions"].get("mode") == "bypass":
            out["permissions"]["mode"] = "default"
    return out


def check_policy(settings: Settings) -> None:
    policy = settings.policy
    if policy.available_models and settings.model.name not in policy.available_models:
        raise ConfigError(
            f"model '{settings.model.name}' is not allowed by policy "
            f"(available: {', '.join(policy.available_models)})"
        )
    if policy.required_minimum_version:
        from importlib.metadata import PackageNotFoundError, version

        try:
            current = version("praxis-platform")
        except PackageNotFoundError:
            return

        def key(v: str) -> tuple:
            return tuple(int(p) if p.isdigit() else 0 for p in v.split("."))

        if key(current) < key(policy.required_minimum_version):
            raise ConfigError(
                f"policy requires praxis {policy.required_minimum_version} or newer "
                f"(installed: {current}); run: praxis code update"
            )


def load_settings(
    cwd: str | Path | None = None,
    *,
    overrides: dict[str, Any] | None = None,
    env: dict[str, str] | None = None,
) -> LoadedSettings:
    env = dict(os.environ if env is None else env)
    cwd_path = Path(cwd or Path.cwd()).resolve()
    home = runtime_home(env)

    layers: list[tuple[str, Path | None, dict[str, Any] | None]] = [
        ("user", home / "settings.toml", None),
        # Written by the app's Settings page (model, keys-free tool switches), never by hand.
        ("app", home / "settings.app.toml", None),
        ("project", cwd_path / ".praxis" / "settings.toml", None),
        ("local", cwd_path / ".praxis" / "settings.local.toml", None),
    ]

    merged: dict[str, Any] = {}
    sources: dict[str, str] = {}
    files: list[Path] = []
    for name, path, _ in layers:
        if path is not None and path.is_file():
            merged = _merge(merged, _read_toml(path), name, sources)
            files.append(path)
    merged = _merge(merged, _env_layer(env), "env", sources)
    if overrides:
        merged = _merge(merged, overrides, "cli", sources)
    merged.pop("policy", None)  # only the managed file may set policy
    managed_path = managed_settings_path(env)
    if managed_path is not None and managed_path.is_file():
        managed = _read_toml(managed_path)
        merged = apply_managed(merged, managed, sources)
        files.append(managed_path)

    try:
        settings = Settings.model_validate(merged)
    except ValidationError as exc:
        raise ConfigError(f"invalid settings: {exc}") from exc
    check_policy(settings)
    if settings.home is None:
        settings = settings.model_copy(update={"home": str(home)})
    return LoadedSettings(
        settings=settings, sources=sources, files=files, cwd=cwd_path, overrides=overrides
    )
