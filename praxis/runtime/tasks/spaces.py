"""Spaces: named project workspaces bundling folders, links and a Space memory (MEMORY.md)."""

from __future__ import annotations

import json
import secrets
import time
from pathlib import Path
from typing import Any


class SpaceStore:
    def __init__(self, home: Path) -> None:
        self.root = Path(home) / "spaces"
        self.index = self.root / "spaces.json"

    def _load(self) -> dict[str, dict[str, Any]]:
        try:
            return json.loads(self.index.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _save(self, data: dict[str, dict[str, Any]]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        self.index.write_text(json.dumps(data, indent=1), encoding="utf-8")

    def _memory_path(self, sid: str) -> Path:
        return self.root / sid / "MEMORY.md"

    def _view(self, space: dict[str, Any]) -> dict[str, Any]:
        path = self._memory_path(space["id"])
        memory = path.read_text(encoding="utf-8") if path.is_file() else ""
        return {**space, "memory": memory}

    @staticmethod
    def _clean(body: dict[str, Any]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        if "name" in body:
            name = str(body["name"]).strip()
            if not name:
                raise ValueError("a space needs a name")
            out["name"] = name[:120]
        if "folders" in body:
            folders = [
                str(Path(f).expanduser().resolve()) for f in body["folders"] if str(f).strip()
            ]
            for f in folders:
                if not Path(f).is_dir():
                    raise ValueError(f"not a folder: {f}")
            out["folders"] = folders
        if "links" in body:
            out["links"] = [str(u)[:500] for u in body["links"] if str(u).strip()][:50]
        if "description" in body:
            out["description"] = str(body["description"])[:1000]
        return out

    def list(self) -> list[dict[str, Any]]:
        return [self._view(s) for s in self._load().values()]

    def get(self, sid: str) -> dict[str, Any] | None:
        space = self._load().get(sid)
        return self._view(space) if space else None

    def create(self, body: dict[str, Any]) -> dict[str, Any]:
        clean = self._clean({"folders": [], "links": [], **body})
        if "name" not in clean:
            raise ValueError("a space needs a name")
        sid = "spc_" + secrets.token_hex(4)
        data = self._load()
        data[sid] = {
            "id": sid,
            "description": "",
            **clean,
            "created": time.strftime("%Y-%m-%dT%H:%M:%S"),
        }
        self._save(data)
        if body.get("memory"):
            self.set_memory(sid, str(body["memory"]))
        return self._view(data[sid])

    def update(self, sid: str, body: dict[str, Any]) -> dict[str, Any]:
        data = self._load()
        if sid not in data:
            raise KeyError(sid)
        data[sid].update(self._clean(body))
        self._save(data)
        if "memory" in body:
            self.set_memory(sid, str(body["memory"]))
        return self._view(data[sid])

    def set_memory(self, sid: str, text: str) -> None:
        path = self._memory_path(sid)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text[:100_000], encoding="utf-8")

    def delete(self, sid: str) -> None:
        import shutil

        data = self._load()
        data.pop(sid, None)
        self._save(data)
        shutil.rmtree(self.root / sid, ignore_errors=True)
