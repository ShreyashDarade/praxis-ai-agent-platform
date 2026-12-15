"""Applies the Liquibase changelog without Liquibase (for the desktop build, which ships no Java).

Reads the same master changelog and formatted-SQL files Liquibase uses, runs each changeset
that is not yet recorded, and records it in Liquibase's own DATABASECHANGELOG table (with a
NULL checksum, which Liquibase fills in on its next run). So a database can move freely
between this applier and the real Liquibase CLI. Every changeset is convergent
(IF [NOT] EXISTS), which is what makes applying them in order safe from any start.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import yaml

CHANGELOG_DIR = Path(__file__).parent / "changelog"
MASTER = CHANGELOG_DIR / "db.changelog-master.yaml"
_HEADER = re.compile(r"^--changeset\s+([^:\s]+):(\S+)(.*)$")

LOCK_KEY = 74_201_337  # pg_advisory_lock id: one applier at a time


@dataclass
class ChangeSet:
    author: str
    id: str
    filename: str
    sql: str
    in_transaction: bool = True


def changesets() -> list[ChangeSet]:
    master = yaml.safe_load(MASTER.read_text(encoding="utf-8"))
    out: list[ChangeSet] = []
    for entry in master.get("databaseChangeLog", []):
        include = entry.get("include") if isinstance(entry, dict) else None
        if not include:
            continue
        path = CHANGELOG_DIR / include["file"]
        filename = f"changes/{path.name}"
        current: ChangeSet | None = None
        lines: list[str] = []
        for line in path.read_text(encoding="utf-8").splitlines():
            m = _HEADER.match(line.strip())
            if m:
                if current:
                    current.sql = "\n".join(lines).strip()
                    out.append(current)
                attrs = m.group(3)
                current = ChangeSet(
                    m.group(1),
                    m.group(2),
                    filename,
                    "",
                    in_transaction="runInTransaction:false" not in attrs,
                )
                lines = []
            elif current is not None and not line.strip().startswith("--rollback"):
                lines.append(line)
        if current:
            current.sql = "\n".join(lines).strip()
            out.append(current)
    return out


async def apply(dsn: str) -> list[str]:
    """Runs pending changesets against a PostgreSQL DSN; returns the ids that ran."""
    import asyncpg

    conn = await asyncpg.connect(dsn.replace("postgresql+asyncpg://", "postgresql://"))
    ran: list[str] = []
    try:
        await conn.execute(f"SELECT pg_advisory_lock({LOCK_KEY})")
        await conn.execute(
            """CREATE TABLE IF NOT EXISTS databasechangelog (
                id varchar(255) NOT NULL, author varchar(255) NOT NULL,
                filename varchar(255) NOT NULL, dateexecuted timestamp NOT NULL,
                orderexecuted integer NOT NULL, exectype varchar(10) NOT NULL,
                md5sum varchar(35), description varchar(255), comments varchar(255),
                tag varchar(255), liquibase varchar(20), contexts varchar(255),
                labels varchar(255), deployment_id varchar(10))"""
        )
        done = {
            (r["id"], r["author"])
            for r in await conn.fetch("SELECT id, author FROM databasechangelog")
        }
        order = await conn.fetchval("SELECT coalesce(max(orderexecuted), 0) FROM databasechangelog")
        for cs in changesets():
            if (cs.id, cs.author) in done or not cs.sql:
                continue
            order += 1
            record = (
                "INSERT INTO databasechangelog (id, author, filename, dateexecuted, orderexecuted,"
                " exectype, md5sum, description, liquibase, deployment_id)"
                " VALUES ($1, $2, $3, now(), $4, 'EXECUTED', NULL, 'sql', 'praxis-embedded',"
                " 'desktop')"
            )
            if cs.in_transaction:
                async with conn.transaction():
                    await conn.execute(cs.sql)
                    await conn.execute(record, cs.id, cs.author, cs.filename, order)
            else:
                await conn.execute(cs.sql)
                await conn.execute(record, cs.id, cs.author, cs.filename, order)
            ran.append(cs.id)
    finally:
        try:
            await conn.execute(f"SELECT pg_advisory_unlock({LOCK_KEY})")
        finally:
            await conn.close()
    return ran
