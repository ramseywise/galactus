"""A small checksummed migration runner over a DB-API connection.

Applies numbered plain-SQL files in order and records each in a ledger table
`applied_migrations(version TEXT PRIMARY KEY, sha256, applied_at, method)`. Behaviour
that matters (app-data-ops §1):

- **Ordered, contiguous.** `discover` takes `NNNN_*.sql` and `NNNN_*.sql.jinja` (the
  template stores migrations as `.sql.jinja`; a rendered project holds `.sql`, and both
  must be readable). It raises when the directory holds an `NNNN_*` file matching
  neither, or when numbers are not contiguous from 0001 or are duplicated.
- **Edited applied file refused.** `apply` raises `MigrationEditedError` naming the file
  when an applied file's sha256 differs from the ledger. `status` reports it `edited`.
  `rehash` rewrites one ledger sha, only with `confirm=True`, and logs an audit line.
- **Orphans refused.** Ledger rows with no file are `orphaned`; `apply` refuses.
- **`status` changes nothing.** On a database without the ledger it reports every file
  `pending` and creates no table.
- **`mark` baselines, never silently.** It takes an explicit version list and
  `confirm=True`, records `method='marked'` (no SQL run), and `status` shows `marked`
  separately from `applied`.
- **The Supabase CLI owns a Supabase database.** If `supabase_migrations.schema_migrations`
  exists, `status` reports from it, and `apply`, `mark` and `rehash` refuse with a message
  naming `supabase db push`. (On sqlite a table named
  `supabase_migrations__schema_migrations` stands in, for tests.)

Transactions, per driver: on Postgres (`dialect="postgres"`, transactional DDL) a file
runs as one script in the connection's transaction together with its ledger insert, then
commits. On sqlite statements run one at a time through `cursor.execute` (never
`executescript`, which commits on its own) inside an explicit `BEGIN`/`COMMIT`, split with
`sqlite3.complete_statement`. A failure rolls back and raises `MigrationFailedError`
naming the file: "schema may be partial; ledger not written" (a driver without
transactional DDL could leave partial schema; the ledger row is still never written).

Rollback: there are no down-migrations (app-data-ops §1.1). A code rollback does not undo
an applied migration; reversal is a manual operator step outside this runner.
"""

from __future__ import annotations

import hashlib
import logging
import re
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

LEDGER = "applied_migrations"
_PATTERN = re.compile(r"^(\d{4})_(.+)\.sql(\.jinja)?$")
_NUMBERED = re.compile(r"^\d{4}_")
_CLI_TABLE = {
    "sqlite": "supabase_migrations__schema_migrations",
    "postgres": "supabase_migrations.schema_migrations",
}
_PLACEHOLDER = {"sqlite": "?", "postgres": "%s"}


class MigrationError(RuntimeError):
    """Base class for runner refusals."""


class MigrationEditedError(MigrationError):
    """An applied migration's file no longer matches its recorded sha256."""


class MigrationOrphanError(MigrationError):
    """The ledger holds a version with no file."""


class MigrationOwnedByCliError(MigrationError):
    """The Supabase CLI manages this database."""


class MigrationFailedError(MigrationError):
    """A migration failed to apply; its ledger row was not written."""


@dataclass(frozen=True)
class Migration:
    version: str
    name: str
    path: Path
    sha256: str
    sql: str


@dataclass(frozen=True)
class Row:
    version: str
    name: str
    state: str
    """applied | marked | pending | edited | orphaned | cli-applied | cli-pending"""
    detail: str = ""


def _dialect(dialect: str) -> str:
    if dialect not in _PLACEHOLDER:
        raise ValueError(f"unknown dialect {dialect!r}; use 'sqlite' or 'postgres'")
    return dialect


def discover(directory: Path) -> list[Migration]:
    """The migration files in `directory`, ordered, validated and checksummed."""
    found: list[Migration] = []
    for path in sorted(Path(directory).iterdir()):
        if not path.is_file() or not _NUMBERED.match(path.name):
            continue
        match = _PATTERN.match(path.name)
        if match is None:
            raise MigrationError(f"{path.name} is numbered but is not NNNN_name.sql[.jinja]")
        raw = path.read_bytes()
        found.append(
            Migration(
                match.group(1),
                match.group(2),
                path,
                hashlib.sha256(raw).hexdigest(),
                raw.decode("utf-8"),
            )
        )
    versions = [m.version for m in found]
    if len(set(versions)) != len(versions):
        raise MigrationError(f"duplicate migration numbers in {directory}: {versions}")
    expected = [f"{i:04d}" for i in range(1, len(found) + 1)]
    if versions != expected:
        raise MigrationError(f"migration numbers are not contiguous from 0001: {versions}")
    return found


def _table_exists(conn: Any, name: str, dialect: str) -> bool:
    cur = conn.cursor()
    try:
        if dialect == "sqlite":
            cur.execute("select 1 from sqlite_master where type = 'table' and name = ?", (name,))
            return cur.fetchone() is not None
        cur.execute("select to_regclass(%s) is not null", (name,))
        return bool(cur.fetchone()[0])
    finally:
        cur.close()


def _cli_owned(conn: Any, dialect: str) -> bool:
    return _table_exists(conn, _CLI_TABLE[dialect], dialect)


def _refuse_if_cli_owned(conn: Any, dialect: str, action: str) -> None:
    if _cli_owned(conn, dialect):
        raise MigrationOwnedByCliError(
            f"{action} refused: the Supabase CLI manages this database "
            "(supabase_migrations.schema_migrations exists); use `supabase db push`"
        )


def _ledger(conn: Any, dialect: str) -> dict[str, tuple[str, str]]:
    """version -> (sha256, method). Empty when the ledger does not exist."""
    if not _table_exists(conn, LEDGER, dialect):
        return {}
    cur = conn.cursor()
    try:
        cur.execute(f"select version, sha256, method from {LEDGER}")
        return {v: (s, m) for v, s, m in cur.fetchall()}
    finally:
        cur.close()


def _create_ledger(conn: Any) -> None:
    cur = conn.cursor()
    try:
        cur.execute(
            f"create table if not exists {LEDGER} ("
            "version text primary key, sha256 text not null, "
            "applied_at text not null, method text not null)"
        )
    finally:
        cur.close()
    conn.commit()


def status(conn: Any, directory: Path, *, dialect: str = "sqlite") -> list[Row]:
    """Where every migration stands. Read-only: creates and writes nothing."""
    _dialect(dialect)
    files = discover(directory)
    if _cli_owned(conn, dialect):
        cur = conn.cursor()
        try:
            cur.execute(f"select version from {_CLI_TABLE[dialect]}")
            seen = {str(r[0]) for r in cur.fetchall()}
        finally:
            cur.close()
        return [
            Row(
                m.version,
                m.name,
                "cli-applied" if m.version in seen else "cli-pending",
                "the Supabase CLI owns this database",
            )
            for m in files
        ]
    ledger = _ledger(conn, dialect)
    rows: list[Row] = []
    for m in files:
        entry = ledger.get(m.version)
        if entry is None:
            rows.append(Row(m.version, m.name, "pending"))
        elif entry[0] != m.sha256:
            rows.append(Row(m.version, m.name, "edited", f"{m.path.name} differs from the ledger"))
        else:
            rows.append(Row(m.version, m.name, "marked" if entry[1] == "marked" else "applied"))
    known = {m.version for m in files}
    for version in sorted(set(ledger) - known):
        rows.append(Row(version, "", "orphaned", "in the ledger, no file"))
    return rows


def _statements(sql: str) -> list[str]:
    """Split a script into statements with sqlite's own completeness test."""
    out: list[str] = []
    buf = ""
    for line in sql.splitlines(keepends=True):
        buf += line
        if sqlite3.complete_statement(buf):
            out.append(buf.strip())
            buf = ""
    if buf.strip():
        out.append(buf.strip())
    return [s for s in out if s]


def _insert_ledger(cur: Any, m: Migration, method: str, ph: str) -> None:
    cur.execute(
        f"insert into {LEDGER} (version, sha256, applied_at, method) "
        f"values ({ph}, {ph}, {ph}, {ph})",
        (m.version, m.sha256, datetime.now(UTC).isoformat(), method),
    )


def apply(conn: Any, directory: Path, *, dialect: str = "sqlite") -> list[str]:
    """Apply every pending migration in order; return the versions applied."""
    _dialect(dialect)
    ph = _PLACEHOLDER[dialect]
    _refuse_if_cli_owned(conn, dialect, "apply")
    files = discover(directory)
    ledger = _ledger(conn, dialect)
    for m in files:
        entry = ledger.get(m.version)
        if entry is not None and entry[0] != m.sha256:
            raise MigrationEditedError(
                f"{m.path.name} was edited after it was applied; add a new migration instead "
                "(or `rehash` with confirm=True if the edit is deliberate)"
            )
    orphans = sorted(set(ledger) - {m.version for m in files})
    if orphans:
        raise MigrationOrphanError(f"ledger versions with no file: {orphans}")
    _create_ledger(conn)
    applied: list[str] = []
    for m in files:
        if m.version in ledger:
            continue
        cur = conn.cursor()
        try:
            if dialect == "sqlite":
                cur.execute("BEGIN")
                for statement in _statements(m.sql):
                    cur.execute(statement)
            else:
                cur.execute(m.sql)
            _insert_ledger(cur, m, "applied", ph)
            conn.commit()
        except Exception as exc:
            conn.rollback()
            raise MigrationFailedError(
                f"{m.path.name} failed ({type(exc).__name__}); "
                "schema may be partial; ledger not written"
            ) from exc
        finally:
            cur.close()
        applied.append(m.version)
    return applied


def mark(
    conn: Any, directory: Path, versions: list[str], *, confirm: bool, dialect: str = "sqlite"
) -> list[str]:
    """Record `versions` as applied without running them (baseline an existing database)."""
    _dialect(dialect)
    if not confirm:
        raise MigrationError(
            "mark records migrations as applied without running them; pass confirm=True"
        )
    _refuse_if_cli_owned(conn, dialect, "mark")
    by_version = {m.version: m for m in discover(directory)}
    unknown = [v for v in versions if v not in by_version]
    if unknown:
        raise MigrationError(f"no such migration version(s): {unknown}")
    _create_ledger(conn)
    existing = _ledger(conn, dialect)
    clash = [v for v in versions if v in existing]
    if clash:
        raise MigrationError(f"already in the ledger: {clash}")
    cur = conn.cursor()
    try:
        for v in versions:
            _insert_ledger(cur, by_version[v], "marked", _PLACEHOLDER[dialect])
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
    log.warning("migrations marked without running: %s", versions)
    return list(versions)


def rehash(
    conn: Any, directory: Path, version: str, *, confirm: bool, dialect: str = "sqlite"
) -> None:
    """Overwrite one ledger sha256 with the file's current one. Deliberate, audited."""
    _dialect(dialect)
    if not confirm:
        raise MigrationError("rehash rewrites a recorded checksum; pass confirm=True")
    _refuse_if_cli_owned(conn, dialect, "rehash")
    by_version = {m.version: m for m in discover(directory)}
    if version not in by_version:
        raise MigrationError(f"no such migration version: {version}")
    ledger = _ledger(conn, dialect)
    if version not in ledger:
        raise MigrationError(f"{version} is not in the ledger")
    ph = _PLACEHOLDER[dialect]
    cur = conn.cursor()
    try:
        cur.execute(
            f"update {LEDGER} set sha256 = {ph} where version = {ph}",
            (by_version[version].sha256, version),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
    log.warning(
        "migration %s checksum rehashed: %s -> %s",
        version,
        ledger[version][0],
        by_version[version].sha256,
    )
