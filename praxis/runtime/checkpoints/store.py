"""Per-session file history, so any turn's edits can be undone.

Before a tool changes a file, `snapshot(path)` saves its current bytes (or
the fact that it did not exist) under the current turn. `rewind(n)` restores
every file touched in turn n and later to its state before turn n began.
Only the FIRST snapshot of a path within a turn counts, which is exactly the
state to return to.

Unrelated changes are preserved: after each agent edit `mark_written(path)`
records the file's hash. If a file has been changed since (by you, an editor or
another tool), rewind reports it as a conflict and leaves it alone unless
`force=True`.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path


@dataclass
class RestoredFile:
    path: str
    action: str  # restored | deleted | conflict


class CheckpointStore:
    def __init__(
        self, directory: Path, *, max_snapshots: int = 1000, max_bytes: int = 50_000_000
    ) -> None:
        self._dir = directory
        self._max_bytes = max_bytes
        self._blobs = directory / "blobs"
        self._index = directory / "index.jsonl"
        self._max = max_snapshots
        self._turn = -1
        self._labels: dict[int, str] = {}
        self._seen: set[tuple[int, str]] = set()
        self._entries: list[dict] = []
        self._after: dict[str, str] = {}  # path -> hash right after the agent's last edit
        self._blobs.mkdir(parents=True, exist_ok=True)
        if self._index.exists():
            for line in self._index.read_text(encoding="utf-8", errors="replace").splitlines():
                try:
                    entry = json.loads(line)
                    entry["turn"], entry["path"]  # noqa: B018 - shape check
                except (ValueError, KeyError, TypeError):
                    continue  # a half-written line from a crash must not block startup
                if entry.get("kind") == "after":
                    self._after[entry["path"]] = entry["sha"]
                    continue
                self._entries.append(entry)
                self._seen.add((entry["turn"], entry["path"]))
                self._turn = max(self._turn, entry["turn"])
                self._labels.setdefault(entry["turn"], entry.get("label", ""))

    @property
    def turn(self) -> int:
        return self._turn

    def begin_turn(self, label: str = "") -> int:
        self._turn += 1
        self._labels[self._turn] = label
        return self._turn

    def snapshot(self, path: Path) -> None:
        path = path.resolve()
        key = (self._turn, str(path))
        if self._turn < 0 or key in self._seen:
            return
        if len(self._entries) >= self._max:
            raise OSError(
                f"checkpoint limit ({self._max}) reached; raise checkpoints.max_snapshots "
                "or start a new session before editing more files"
            )
        if path.is_dir():
            raise OSError(f"cannot snapshot a directory: {path}")
        existed = path.is_file()
        if existed and path.stat().st_size > self._max_bytes:
            raise OSError(f"{path} is too large to checkpoint ({path.stat().st_size:,} bytes)")
        blob = f"{len(self._entries):06d}.bin"
        if existed:
            (self._blobs / blob).write_bytes(path.read_bytes())
        entry = {
            "turn": self._turn,
            "path": str(path),
            "existed": existed,
            "blob": blob if existed else None,
            "label": self._labels.get(self._turn, ""),
        }
        self._entries.append(entry)
        self._seen.add(key)
        with self._index.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry) + "\n")

    def turns(self) -> list[dict]:
        """One row per turn that changed files: {turn, label, files}."""
        rows: dict[int, dict] = {}
        for entry in self._entries:
            row = rows.setdefault(
                entry["turn"], {"turn": entry["turn"], "label": entry.get("label", ""), "files": []}
            )
            row["files"].append(entry["path"])
        return [rows[t] for t in sorted(rows)]

    @staticmethod
    def _sha(path: Path) -> str | None:
        return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None

    def mark_written(self, path: Path) -> None:
        """Remember what the agent left in `path`, to detect later outside edits."""
        path = path.resolve()
        sha = self._sha(path) or "absent"
        self._after[str(path)] = sha
        with self._index.open("a", encoding="utf-8") as handle:
            handle.write(
                json.dumps({"kind": "after", "turn": self._turn, "path": str(path), "sha": sha})
                + "\n"
            )

    def conflicts(self, to_turn: int) -> list[str]:
        """Files touched since `to_turn` that were changed outside the agent afterwards."""
        out = []
        for path in {e["path"] for e in self._entries if e["turn"] >= to_turn}:
            expected = self._after.get(path)
            if expected is not None and (self._sha(Path(path)) or "absent") != expected:
                out.append(path)
        return sorted(out)

    def rewind(self, to_turn: int, *, force: bool = False) -> list[RestoredFile]:
        """Undo the file changes of `to_turn` and every later turn.

        Files changed outside the agent since its last edit are skipped (reported as
        `conflict`) unless `force`, so a rewind never silently destroys your work.
        """
        restored: list[RestoredFile] = []
        skip = set() if force else set(self.conflicts(to_turn))
        restored += [RestoredFile(p, "conflict") for p in sorted(skip)]
        for entry in reversed([e for e in self._entries if e["turn"] >= to_turn]):
            path = Path(entry["path"])
            if entry["path"] in skip:
                continue
            if entry["existed"]:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes((self._blobs / entry["blob"]).read_bytes())
                restored.append(RestoredFile(str(path), "restored"))
            elif path.exists():
                path.unlink()
                restored.append(RestoredFile(str(path), "deleted"))
        kept = [e for e in self._entries if e["turn"] < to_turn]
        self._entries = kept
        self._seen = {(e["turn"], e["path"]) for e in kept}
        self._turn = to_turn - 1
        for path in {e["path"] for e in self._entries} | set(self._after):
            if not any(e["path"] == path for e in kept):
                self._after.pop(path, None)
        lines = [json.dumps(e) for e in kept]
        lines += [
            json.dumps({"kind": "after", "turn": -1, "path": p, "sha": h})
            for p, h in self._after.items()
        ]
        self._index.write_text("".join(ln + "\n" for ln in lines), encoding="utf-8")
        return restored
