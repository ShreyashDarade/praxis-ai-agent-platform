# praxis/connectors/web/settings.py
"""The web-tools deployment toggle, parsed by pydantic-settings.

Kept apart from `praxis.config.Settings` on purpose: the web skills
decide whether to register at import time, and constructing the full
`Settings` there would make importing a skill depend on unrelated
required settings (`PRAXIS_DATABASE_URL`). Only the process environment
is read, as before; boolean spelling (`1/true/yes/on`, `0/false/no/off`)
is pydantic's.
"""

from __future__ import annotations

import structlog
from pydantic import ValidationError
from pydantic_settings import BaseSettings, SettingsConfigDict

_logger = structlog.get_logger(__name__)


class WebToolsSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="PRAXIS_", extra="ignore")

    web_tools_enabled: bool = False


def web_tools_enabled() -> bool:
    """Whether the web skills should register. An unparseable value is off."""
    try:
        return WebToolsSettings().web_tools_enabled
    except ValidationError as exc:
        _logger.warning("web_tools_toggle_invalid", error=str(exc).splitlines()[0])
        return False
