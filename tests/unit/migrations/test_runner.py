"""Liquibase runner: URL translation, argv hygiene, failure reporting."""
import subprocess
from pathlib import Path

import pytest

from praxis.migrations import runner as sm


def test_asyncpg_url_becomes_jdbc_with_separate_credentials():
    conn = sm.jdbc_connection("postgresql+asyncpg://praxis:s3cr3t@db.internal:5433/praxis")

    assert conn.url == "jdbc:postgresql://db.internal:5433/praxis"
    assert (conn.username, conn.password) == ("praxis", "s3cr3t")


def test_defaults_and_sslmode_passthrough():
    conn = sm.jdbc_connection("postgresql+asyncpg://u@/d?sslmode=require&prepared_statement_cache_size=0")

    assert conn.url == "jdbc:postgresql://localhost:5432/d?sslmode=require"
    assert conn.password is None


def test_non_postgres_url_is_rejected():
    with pytest.raises(sm.LiquibaseError, match="only PostgreSQL"):
        sm.jdbc_connection("sqlite+aiosqlite:///x.db")


def test_command_never_contains_the_password():
    conn = sm.jdbc_connection("postgresql+asyncpg://u:hunter2@h/d")

    argv = sm.build_command("liquibase", conn, "update")

    assert "hunter2" not in " ".join(argv)
    assert argv[-1] == "update"
    assert f"--changelog-file={sm.CHANGELOG_FILE}" in argv


def test_credentials_travel_in_the_environment():
    conn = sm.jdbc_connection("postgresql+asyncpg://u:hunter2@h/d")

    env = sm._environment(conn)

    assert env["LIQUIBASE_COMMAND_USERNAME"] == "u"
    assert env["LIQUIBASE_COMMAND_PASSWORD"] == "hunter2"


def test_missing_binary_explains_how_to_fix_it(monkeypatch):
    monkeypatch.setattr(sm.shutil, "which", lambda _name: None)

    with pytest.raises(sm.LiquibaseNotFoundError, match="docker compose run --rm migrate"):
        sm.resolve_binary()


def test_failure_surfaces_the_tail_of_liquibase_output(monkeypatch):
    monkeypatch.setattr(sm, "resolve_binary", lambda _b=None: "liquibase")
    monkeypatch.setattr(
        sm.subprocess,
        "run",
        lambda *a, **k: subprocess.CompletedProcess(a, 1, stdout="", stderr="ERROR: boom"),
    )

    with pytest.raises(sm.LiquibaseError, match="boom"):
        sm.update("postgresql+asyncpg://u@h/d")


def test_changelog_includes_every_changes_file_exactly_once():
    """A forgotten include silently skips a migration, so pin the invariant."""
    master = (sm.MIGRATIONS_DIR / sm.CHANGELOG_FILE).read_text(encoding="utf-8")
    on_disk = sorted(p.name for p in (Path(sm.MIGRATIONS_DIR) / "changes").glob("*.sql"))

    assert on_disk, "no changesets found"
    for name in on_disk:
        assert master.count(f"changes/{name}") == 1, name


def test_every_changeset_file_is_formatted_sql_and_has_a_rollback():
    for path in (sm.MIGRATIONS_DIR / "changes").glob("*.sql"):
        text = path.read_text(encoding="utf-8")
        assert text.startswith("--liquibase formatted sql"), path.name
        assert "--changeset praxis:" in text, path.name
        assert "--rollback" in text, f"{path.name} has no rollback"
