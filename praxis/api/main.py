"""FastAPI application entrypoint (spec section 14).

Only the HTTP application lives here: the app object, its lifespan and the
routers. Shared services are built in `praxis.api.container`.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import structlog
from fastapi import Depends, FastAPI

from praxis.api import container
from praxis.api.dependencies import require
from praxis.api.routes import (
    admin,
    agents,
    attachments,
    conversations,
    dashboards,
    health,
    identity,
    investigations,
    memory,
    schedules,
    semantic,
    skills,
    tasks,
)
from praxis.api.web import mount_web
from praxis.config import Settings
from praxis.persistence.db import dispose_shared_engines
from praxis.security.policy import Permission

_logger = structlog.get_logger(__name__)


@asynccontextmanager
async def _lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """Startup/shutdown: the default tenant, the scheduler, the shared DB pool."""
    await container.bootstrap_default_tenant()
    if container.scheduler is not None:
        # Started here rather than at import: background jobs belong to a running
        # application, not to the act of importing a module.
        container.scheduler.start()
    try:
        yield
    finally:
        if container.scheduler is not None:
            container.scheduler.shutdown()
        await dispose_shared_engines()


app = FastAPI(title="Praxis", lifespan=_lifespan)


def _mount_code_api(target: FastAPI) -> None:
    """Mounts the engineering runtime at /code when enabled (see Settings.code_api_enabled)."""
    try:
        settings = Settings()
    except Exception:  # noqa: BLE001 - unconfigured process (e.g. tooling importing the app)
        return
    if not settings.code_api_enabled:
        return
    if not settings.auth_enabled:
        _logger.warning("code_api_not_mounted", reason="code_api_enabled requires auth_enabled")
        return
    from praxis.runtime.config import load_settings
    from praxis.runtime.server import SessionManager
    from praxis.runtime.server.http import create_app as create_code_app

    overrides = {}
    if settings.code_api_workspace:
        overrides = {"server": {"allowed_cwd_roots": [settings.code_api_workspace]}}
    loaded = load_settings(settings.code_api_workspace, overrides=overrides)
    from praxis.runtime.server import handoff

    gate = Depends(require(Permission.CODE_EXECUTE))
    manager = SessionManager(loaded)
    # The same sessions serve Task hand-offs (praxis.skills.run_in_code_session).
    handoff.set_manager(manager)
    target.mount("/code", create_code_app(manager, extra_dependencies=[gate]))
    _logger.info("code_api_mounted", workspace=settings.code_api_workspace)


for _module in (
    health,
    attachments,
    tasks,
    admin,
    dashboards,
    schedules,
    conversations,
    skills,
    agents,
    memory,
    semantic,
    investigations,
    identity,
):
    app.include_router(_module.router)

_mount_code_api(app)
mount_web(app)
