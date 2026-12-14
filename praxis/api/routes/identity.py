"""`GET /me`: who the caller is and what they may do.

The web console calls this right after sign-in to decide which areas to
show. It needs only a valid credential (no particular permission), and
returns nothing the caller does not already hold: their own identity, the
effective permissions their roles and key scopes grant, and which optional
surfaces this deployment exposes.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request

from praxis.api.dependencies import CurrentPrincipal
from praxis.config import Settings
from praxis.security.policy import PolicyEngine

router = APIRouter()


@router.get("/me")
async def whoami(principal: CurrentPrincipal, request: Request) -> dict[str, Any]:
    settings = Settings()
    code_mounted = any(getattr(r, "path", "") == "/code" for r in request.app.routes)
    return {
        "tenant_id": principal.tenant_id,
        "user_id": principal.user_id,
        "email": principal.email,
        "roles": list(principal.roles),
        "scopes": None if principal.scopes is None else list(principal.scopes),
        "is_system": principal.is_system,
        "permissions": sorted(p.value for p in PolicyEngine.effective_permissions(principal)),
        "features": {
            "auth_enabled": settings.auth_enabled,
            "execution_mode": settings.execution_mode,
            "code_api": code_mounted,
            "web_tools": settings.web_tools_enabled,
        },
    }
