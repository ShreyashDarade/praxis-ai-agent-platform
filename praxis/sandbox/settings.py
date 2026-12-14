# praxis/sandbox/settings.py
"""Sandbox configuration, parsed and validated by pydantic-settings.

Every isolation bound of the Docker sandbox and every scratchpad limit is
a typed, range-checked setting instead of a module constant, so an
operator can tune them per deployment (`PRAXIS_SANDBOX_MEM_LIMIT=512m`)
and a bad value fails at startup rather than at the first run.

Kept apart from `praxis.config.Settings` so the skill can decide whether
to register at import time without requiring `PRAXIS_DATABASE_URL`.
The older variable names (`PRAXIS_DOCKER_HOST`, `PRAXIS_SCRATCHPAD_ROOT`,
`PRAXIS_SANDBOX_SKILL_ENABLED`) still work.
"""

from __future__ import annotations

from functools import lru_cache

import structlog
from pydantic import AliasChoices, Field, ValidationError, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_logger = structlog.get_logger(__name__)


class SandboxSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="PRAXIS_SANDBOX_", extra="ignore")

    skill_enabled: bool = False
    docker_host: str | None = Field(
        default=None,
        validation_alias=AliasChoices("PRAXIS_SANDBOX_DOCKER_HOST", "PRAXIS_DOCKER_HOST"),
    )

    # Container isolation bounds (see DockerSandboxExecutor for what each prevents).
    # A pinned, small image: never "python:latest", which drifts between pulls.
    image: str = Field(default="python:3.11-slim", min_length=1)
    mem_limit: str = Field(default="256m", pattern=r"^\d+[bkmg]$")
    cpu_limit: float = Field(default=1.0, gt=0, le=64)
    pids_limit: int = Field(default=128, ge=16, le=32768)
    tmpfs_bytes: int = Field(default=64 * 1024 * 1024, ge=1024 * 1024)

    default_timeout_seconds: int = Field(default=30, ge=1)
    max_timeout_seconds: int = Field(default=300, ge=1, le=3600)

    # Scratchpad (the only writable path shared with the container).
    scratchpad_root: str = Field(
        default="./data/scratchpad",
        validation_alias=AliasChoices("PRAXIS_SANDBOX_SCRATCHPAD_ROOT", "PRAXIS_SCRATCHPAD_ROOT"),
    )
    max_file_bytes: int = Field(default=1024 * 1024, ge=1)
    max_total_bytes: int = Field(default=16 * 1024 * 1024, ge=1)
    max_files: int = Field(default=100, ge=1, le=10_000)
    # Produced text files up to this size come back inline in the result.
    inline_bytes: int = Field(default=20_000, ge=0)

    @model_validator(mode="after")
    def _consistent(self) -> SandboxSettings:
        if self.default_timeout_seconds > self.max_timeout_seconds:
            raise ValueError("default_timeout_seconds cannot exceed max_timeout_seconds")
        if self.max_file_bytes > self.max_total_bytes:
            raise ValueError("max_file_bytes cannot exceed max_total_bytes")
        return self


@lru_cache(maxsize=1)
def sandbox_settings() -> SandboxSettings:
    return SandboxSettings()


def skill_enabled() -> bool:
    """Whether `run_in_sandbox` should register. Invalid sandbox config is off."""
    try:
        return sandbox_settings().skill_enabled
    except ValidationError as exc:
        _logger.warning("sandbox_settings_invalid", error=str(exc).splitlines()[0])
        return False
