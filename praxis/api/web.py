"""Serves the built web frontend from the API process.

- `/app/...` is the operator console (a single-page app). Any path under
  `/app` that is not a built file returns `index.html`, so a reload on a
  client-side route (`/app/tasks/123`) still works.
- `/site/` is the launch page (`/` redirects there).

Nothing is mounted when the build is missing (a backend-only checkout), so
the API behaves exactly as before.
"""

from __future__ import annotations

from pathlib import Path

import structlog
from fastapi import FastAPI
from fastapi.responses import RedirectResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.staticfiles import StaticFiles

_logger = structlog.get_logger(__name__)
WEB_ROOT = Path(__file__).resolve().parent.parent / "web"


class _SpaFiles(StaticFiles):
    """StaticFiles that answers unknown paths with the app shell."""

    async def get_response(self, path, scope):
        try:
            return await super().get_response(path, scope)
        except StarletteHTTPException as exc:
            if exc.status_code != 404 or "." in Path(path).name:
                raise  # a missing asset is a real 404, not the shell
            return await super().get_response("index.html", scope)


def mount_web(app: FastAPI, root: Path = WEB_ROOT) -> None:
    console, site = root / "console", root / "site"
    if (console / "index.html").is_file():
        app.mount("/app", _SpaFiles(directory=console, html=True), name="console")
    else:
        _logger.info("web_console_not_built", expected=str(console))
    if (site / "index.html").is_file():
        # Served under /site/ so the page's relative asset paths resolve the
        # same way here as on any static host.
        app.mount("/site", StaticFiles(directory=site, html=True), name="site")

        @app.get("/", include_in_schema=False)
        async def landing() -> RedirectResponse:
            return RedirectResponse("/site/")
    elif (console / "index.html").is_file():

        @app.get("/", include_in_schema=False)
        async def to_console() -> RedirectResponse:
            return RedirectResponse("/app/")
