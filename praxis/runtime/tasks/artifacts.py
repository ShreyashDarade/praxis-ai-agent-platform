"""Artifacts: live HTML pages the agent publishes, with versions, a key-value store and comments.

Each artifact lives in <home>/artifacts/<id>/: v1.html, v2.html, ... plus meta.json,
db.json and comments.json. Pages are served at /a/<id>/<secret>/ (the secret is the
capability: no login needed, unguessable) and get a tiny `praxis` SDK:

    await praxis.db.get("key") / praxis.db.set("key", value) / praxis.db.list()

The console shows them in a sandboxed iframe (scripts on, opaque origin), so a page can
never read the console's session or API key.
"""

from __future__ import annotations

import json
import secrets
import time
from pathlib import Path
from typing import Any

SDK = """<script>
(() => {
  const base = location.pathname.replace(/\\/+$/, "");
  const call = async (method, path, body) => {
    const r = await fetch(base + "/db" + path, { method,
      headers: body === undefined ? {} : { "Content-Type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body) });
    if (!r.ok) throw new Error("praxis db " + r.status);
    return r.json();
  };
  window.praxis = { db: {
    get: async (k) => (await call("GET", "/" + encodeURIComponent(k))).value,
    set: (k, v) => call("PUT", "/" + encodeURIComponent(k), { value: v }),
    list: async () => (await call("GET", "")).keys,
  } };
})();
</script>"""

MAX_HTML = 2_000_000
MAX_DB_BYTES = 1_000_000


class ArtifactStore:
    def __init__(self, home: Path) -> None:
        self.root = Path(home) / "artifacts"

    def _dir(self, aid: str) -> Path:
        if not aid.isalnum():
            raise KeyError(aid)
        return self.root / aid

    def _meta(self, aid: str) -> dict[str, Any]:
        return json.loads((self._dir(aid) / "meta.json").read_text(encoding="utf-8"))

    def _save_meta(self, aid: str, meta: dict[str, Any]) -> None:
        (self._dir(aid) / "meta.json").write_text(json.dumps(meta, indent=1), encoding="utf-8")

    def create(self, title: str, html: str, session: str = "") -> dict[str, Any]:
        if len(html) > MAX_HTML:
            raise ValueError("the page is larger than 2 MB")
        aid = secrets.token_hex(6)
        folder = self._dir(aid)
        folder.mkdir(parents=True)
        (folder / "v1.html").write_text(html, encoding="utf-8")
        meta = {
            "id": aid,
            "title": title[:200],
            "secret": secrets.token_urlsafe(18),
            "versions": [{"n": 1, "at": time.strftime("%Y-%m-%dT%H:%M:%S"), "note": "created"}],
            "session": session,
            "created": time.strftime("%Y-%m-%dT%H:%M:%S"),
        }
        self._save_meta(aid, meta)
        return meta

    def update(self, aid: str, html: str, note: str = "") -> dict[str, Any]:
        if len(html) > MAX_HTML:
            raise ValueError("the page is larger than 2 MB")
        meta = self._meta(aid)
        n = len(meta["versions"]) + 1
        (self._dir(aid) / f"v{n}.html").write_text(html, encoding="utf-8")
        meta["versions"].append(
            {"n": n, "at": time.strftime("%Y-%m-%dT%H:%M:%S"), "note": note[:200]}
        )
        self._save_meta(aid, meta)
        return meta

    def get(self, aid: str) -> dict[str, Any]:
        return self._meta(aid)

    def list(self) -> list[dict[str, Any]]:
        out = []
        for folder in sorted(self.root.glob("*"), key=lambda p: p.stat().st_mtime, reverse=True):
            try:
                out.append(json.loads((folder / "meta.json").read_text(encoding="utf-8")))
            except (OSError, ValueError):
                continue
        return out

    def delete(self, aid: str) -> None:
        import shutil

        shutil.rmtree(self._dir(aid), ignore_errors=True)

    def page(self, aid: str, secret: str, version: int | None = None) -> str:
        meta = self._meta(aid)
        if not secrets.compare_digest(secret, meta["secret"]):
            raise PermissionError("wrong artifact link")
        n = version or len(meta["versions"])
        html = (self._dir(aid) / f"v{n}.html").read_text(encoding="utf-8")
        if "<head>" in html:
            return html.replace("<head>", "<head>" + SDK, 1)
        return SDK + html

    def check(self, aid: str, secret: str) -> None:
        if not secrets.compare_digest(secret, self._meta(aid)["secret"]):
            raise PermissionError("wrong artifact link")

    def db(self, aid: str) -> dict[str, Any]:
        try:
            return json.loads((self._dir(aid) / "db.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def db_set(self, aid: str, key: str, value: Any) -> None:
        data = self.db(aid)
        data[key[:200]] = value
        raw = json.dumps(data)
        if len(raw) > MAX_DB_BYTES:
            raise ValueError("the artifact's store is full (1 MB)")
        (self._dir(aid) / "db.json").write_text(raw, encoding="utf-8")

    def comments(self, aid: str) -> list[dict[str, Any]]:
        try:
            return json.loads((self._dir(aid) / "comments.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []

    def comment(self, aid: str, text: str, author: str = "user") -> dict[str, Any]:
        items = self.comments(aid)
        row = {
            "id": secrets.token_hex(3),
            "text": text[:4000],
            "author": author,
            "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "resolved": False,
        }
        items.append(row)
        (self._dir(aid) / "comments.json").write_text(json.dumps(items, indent=1), encoding="utf-8")
        return row
