"""Applies the database schema with Liquibase.

The changelog lives in `praxis/migrations/changelog/` (see `db.changelog-master.yaml`).
Liquibase is a JVM tool, so Praxis shells out to its CLI rather than
embedding it; this module owns the only translation that needs care:
Praxis speaks an async SQLAlchemy URL
(`postgresql+asyncpg://user:pass@host:5432/db`) and Liquibase wants a JDBC
URL plus separate credentials.

The password is passed through the environment (`LIQUIBASE_COMMAND_PASSWORD`)
and never on the command line, where any local user could read it from the
process list.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy.engine import make_url

MIGRATIONS_DIR = Path(__file__).resolve().parent / "changelog"
CHANGELOG_FILE = "db.changelog-master.yaml"

_TAIL_LINES = 25


class LiquibaseError(RuntimeError):
    """Liquibase could not be run, or reported a failure."""


class LiquibaseNotFoundError(LiquibaseError):
    """The Liquibase CLI is not installed or not on PATH."""


@dataclass(frozen=True)
class JdbcConnection:
    url: str
    username: str | None
    password: str | None


def jdbc_connection(database_url: str) -> JdbcConnection:
    """`postgresql+asyncpg://u:p@h:5432/d?sslmode=require` -> JDBC parts."""
    parsed = make_url(database_url)
    if not parsed.drivername.startswith("postgresql"):
        raise LiquibaseError(
            f"only PostgreSQL is supported for schema migration, got '{parsed.drivername}'"
        )
    if not parsed.database:
        raise LiquibaseError("database_url has no database name")
    url = f"jdbc:postgresql://{parsed.host or 'localhost'}:{parsed.port or 5432}/{parsed.database}"
    if parsed.query:
        # asyncpg and pgjdbc both understand `sslmode`; other asyncpg-only
        # options would make the JDBC driver reject the connection.
        passthrough = {k: v for k, v in parsed.query.items() if k in {"sslmode"}}
        if passthrough:
            url += "?" + "&".join(f"{k}={v}" for k, v in passthrough.items())
    return JdbcConnection(url=url, username=parsed.username, password=parsed.password)


def resolve_binary(configured: str | None = None) -> str:
    """The Liquibase executable: the configured path, else `liquibase` on PATH."""
    found = shutil.which(configured) if configured else shutil.which("liquibase")
    if found is None:
        raise LiquibaseNotFoundError(
            "the Liquibase CLI was not found. Install it (https://docs.liquibase.com), "
            "set PRAXIS_LIQUIBASE_BIN to its path, or apply the schema with Docker: "
            "`docker compose run --rm migrate`."
        )
    return found


def build_command(binary: str, connection: JdbcConnection, *subcommand: str) -> list[str]:
    """The argv for one Liquibase invocation. Contains no credentials."""
    return [
        binary,
        f"--search-path={MIGRATIONS_DIR}",
        f"--changelog-file={CHANGELOG_FILE}",
        f"--url={connection.url}",
        *subcommand,
    ]


def _environment(connection: JdbcConnection) -> dict[str, str]:
    env = dict(os.environ)
    if connection.username is not None:
        env["LIQUIBASE_COMMAND_USERNAME"] = connection.username
    if connection.password is not None:
        env["LIQUIBASE_COMMAND_PASSWORD"] = connection.password
    return env


def run(database_url: str, *subcommand: str, binary: str | None = None) -> str:
    """Runs one Liquibase subcommand (default use: `update`); returns its output."""
    connection = jdbc_connection(database_url)
    argv = build_command(resolve_binary(binary), connection, *subcommand)
    completed = subprocess.run(  # noqa: S603 - argv is built here, never from user input
        argv,
        env=_environment(connection),
        capture_output=True,
        text=True,
        check=False,
    )
    output = (completed.stdout or "") + (completed.stderr or "")
    if completed.returncode != 0:
        tail = "\n".join(output.strip().splitlines()[-_TAIL_LINES:])
        raise LiquibaseError(f"liquibase {' '.join(subcommand)} failed:\n{tail}")
    return output


def update(database_url: str, *, binary: str | None = None) -> str:
    """Applies every pending changeset (idempotent)."""
    return run(database_url, "update", binary=binary)
