"""A marketplace is a catalog: a `marketplace.toml` (or .json) listing plugins.

    name = "team-plugins"
    [[plugins]]
    name = "git-helper"
    description = "Commit message and PR helpers"
    version = "1.0.0"
    source = { type = "path", path = "plugins/git-helper" }   # relative to the catalog
    # or: source = { type = "git", url = "https://...", ref = "main" }

A catalog location is a directory, a catalog file, or a git URL.
"""

from __future__ import annotations

import json
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from praxis.runtime.kernel.errors import RuntimeFault
from praxis.runtime.kernel.shell import run_command


class MarketplaceError(RuntimeFault):
    pass


@dataclass
class MarketplaceEntry:
    name: str
    description: str
    version: str
    source: dict
    catalog: str
    catalog_dir: Path = field(default_factory=Path)


class Marketplace:
    def __init__(self, name: str, entries: list[MarketplaceEntry], location: str) -> None:
        self.name = name
        self.entries = entries
        self.location = location

    @classmethod
    async def load(cls, location: str, cache_dir: Path) -> Marketplace:
        path = Path(location).expanduser()
        if not path.exists() and ("://" in location or location.endswith(".git")):
            path = await cls._clone(location, cache_dir)
        if path.is_dir():
            for candidate in ("marketplace.toml", "marketplace.json"):
                if (path / candidate).is_file():
                    path = path / candidate
                    break
        if not path.is_file():
            raise MarketplaceError(f"no marketplace catalog at {location}")
        raw = path.read_text(encoding="utf-8")
        data = json.loads(raw) if path.suffix == ".json" else tomllib.loads(raw)
        entries = [
            MarketplaceEntry(
                name=p["name"],
                description=p.get("description", ""),
                version=p.get("version", "0"),
                source=p["source"],
                catalog=location,
                catalog_dir=path.parent,
            )
            for p in data.get("plugins", [])
        ]
        return cls(data.get("name", path.parent.name), entries, location)

    @staticmethod
    async def _clone(url: str, cache_dir: Path) -> Path:
        target = cache_dir / url.replace("://", "_").replace("/", "_").replace(":", "_")
        if target.exists():
            result = await run_command("git pull --ff-only", cwd=target, timeout=120)
        else:
            cache_dir.mkdir(parents=True, exist_ok=True)
            result = await run_command(
                f'git clone --depth 1 "{url}" "{target}"', cwd=cache_dir, timeout=300
            )
        if result.exit_code != 0:
            raise MarketplaceError(f"could not fetch marketplace {url}: {result.output.strip()}")
        return target

    def search(self, query: str = "") -> list[MarketplaceEntry]:
        q = query.lower()
        return [e for e in self.entries if q in e.name.lower() or q in e.description.lower()]

    def find(self, name: str) -> MarketplaceEntry | None:
        return next((e for e in self.entries if e.name == name), None)
