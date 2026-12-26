"""Migration runner: ordered, checksummed, refuses an edited applied file."""

from __future__ import annotations

import hashlib
import re
import sqlite3
from pathlib import Path

import pytest

from core.migrations import runner
from core.migrations.runner import (
    MigrationEditedError,
    MigrationError,
    MigrationFailedError,
    MigrationOrphanError,
    MigrationOwnedByCliError,
    apply,
    discover,
    mark,
    rehash,
    status,
)

SUPABASE_MIGRATIONS = Path(__file__).resolve().parents[4] / "supabase" / "migrations"

# Released sources. A change here is a new migration, never an edit (app-data-ops §1.2).
RELEASED_SHA256 = {
    "0001_tenancy.sql.jinja": "d362a907719b58b32c74b53622bca22bcf2bab1632cd510ae287a588df6671ec",
    "0002_items_description.sql.jinja": "f4552c8c45b0e652dbb07d2465d1f9cb6f7ce49f52d9042db0e243f159fdc5c2",
}


@pytest.fixture
def conn():
    c = sqlite3.connect(":memory:")
    yield c
    c.close()


@pytest.fixture
def mdir(tmp_path):
    d = tmp_path / "migrations"
    d.mkdir()
    (d / "0001_items.sql").write_text(
        "create table items (id integer primary key, title text);\n"
        "insert into items (title) values ('a');\n"
    )
    (d / "0002_description.sql").write_text(
        "-- expand only\nalter table items add column description text;\n"
    )
    return d


def _tables(conn):
    return {r[0] for r in conn.execute("select name from sqlite_master where type='table'")}


def _ledger_rows(conn):
    return conn.execute(
        "select version, method from applied_migrations order by version"
    ).fetchall()


def test_applies_in_order(conn, mdir):
    assert apply(conn, mdir) == ["0001", "0002"]
    assert [r[0] for r in _ledger_rows(conn)] == ["0001", "0002"]
    assert [c[1] for c in conn.execute("pragma table_info(items)")] == [
        "id",
        "title",
        "description",
    ]


def test_rerun_applies_nothing_and_records_one_row(conn, mdir):
    apply(conn, mdir)
    assert apply(conn, mdir) == []
    assert len(_ledger_rows(conn)) == 2


def test_apply_refuses_edited_migration(conn, mdir):
    apply(conn, mdir)
    (mdir / "0001_items.sql").write_text("create table items (id integer);\n")
    with pytest.raises(MigrationEditedError, match=r"0001_items\.sql"):
        apply(conn, mdir)
    states = {r.version: r.state for r in status(conn, mdir)}
    assert states == {"0001": "edited", "0002": "applied"}


def test_edit_refuses_even_with_new_pending_file(conn, mdir):
    apply(conn, mdir)
    (mdir / "0002_description.sql").write_text("select 1;\n")
    (mdir / "0003_more.sql").write_text("create table t3 (x integer);\n")
    with pytest.raises(MigrationEditedError, match=r"0002_description\.sql"):
        apply(conn, mdir)
    assert "t3" not in _tables(conn)


def test_rehash_needs_confirm_and_clears_edited(conn, mdir):
    apply(conn, mdir)
    (mdir / "0002_description.sql").write_text(
        "-- reworded comment\nalter table items add column description text;\n"
    )
    with pytest.raises(MigrationError):
        rehash(conn, mdir, "0002", confirm=False)
    rehash(conn, mdir, "0002", confirm=True)
    assert {r.state for r in status(conn, mdir)} == {"applied"}


def test_status_on_fresh_database_creates_nothing(conn, mdir):
    rows = status(conn, mdir)
    assert [r.state for r in rows] == ["pending", "pending"]
    assert _tables(conn) == set()


def test_failing_script_leaves_no_ledger_row_and_stops_later_files(conn, mdir):
    (mdir / "0002_description.sql").write_text(
        "alter table items add column description text;\nselect * from no_such_table;\n"
    )
    (mdir / "0003_later.sql").write_text("create table later (x integer);\n")
    with pytest.raises(MigrationFailedError, match="ledger not written") as err:
        apply(conn, mdir)
    assert "0002_description.sql" in str(err.value)
    assert [r[0] for r in _ledger_rows(conn)] == ["0001"]
    assert "later" not in _tables(conn)
    # the first statement of the failed file was rolled back with it (sqlite DDL is transactional)
    assert "description" not in [c[1] for c in conn.execute("pragma table_info(items)")]


def test_failure_between_statements_leaves_no_ledger_row(conn, mdir, monkeypatch):
    real = runner._statements

    def two_then_fail(sql):
        stmts = real(sql)
        return [*stmts, "this is not sql"] if "alter table" in sql else stmts

    monkeypatch.setattr(runner, "_statements", two_then_fail)
    with pytest.raises(MigrationFailedError):
        apply(conn, mdir)
    assert [r[0] for r in _ledger_rows(conn)] == ["0001"]


def test_mark_baselines_without_running_and_status_shows_marked(conn, mdir):
    with pytest.raises(MigrationError):
        mark(conn, mdir, ["0001"], confirm=False)
    mark(conn, mdir, ["0001"], confirm=True)
    assert "items" not in _tables(conn)  # never ran
    states = {r.version: r.state for r in status(conn, mdir)}
    assert states == {"0001": "marked", "0002": "pending"}
    assert _ledger_rows(conn) == [("0001", "marked")]


def test_mark_unknown_version_refused(conn, mdir):
    with pytest.raises(MigrationError):
        mark(conn, mdir, ["0009"], confirm=True)


def test_gap_in_numbering_refused(mdir):
    (mdir / "0004_gap.sql").write_text("select 1;\n")
    with pytest.raises(MigrationError, match="contiguous"):
        discover(mdir)


def test_duplicate_number_refused(mdir):
    (mdir / "0002_other.sql").write_text("select 1;\n")
    with pytest.raises(MigrationError, match="duplicate"):
        discover(mdir)


def test_numbered_file_with_wrong_name_refused(mdir):
    (mdir / "0003_oops.txt").write_text("select 1;\n")
    with pytest.raises(MigrationError, match=r"0003_oops\.txt"):
        discover(mdir)


def test_jinja_suffix_accepted(tmp_path):
    (tmp_path / "0001_a.sql.jinja").write_text("-- x\nselect 1;\n")
    assert [m.version for m in discover(tmp_path)] == ["0001"]


def test_orphaned_ledger_row_reported_and_refuses_apply(conn, mdir):
    apply(conn, mdir)
    (mdir / "0002_description.sql").unlink()
    states = {r.version: r.state for r in status(conn, mdir)}
    assert states["0002"] == "orphaned"
    with pytest.raises(MigrationOrphanError):
        apply(conn, mdir)


def test_cli_owned_database_refuses_apply_and_mark_but_reports_status(conn, mdir):
    conn.execute("create table supabase_migrations__schema_migrations (version text)")
    conn.execute("insert into supabase_migrations__schema_migrations values ('0001')")
    conn.commit()
    with pytest.raises(MigrationOwnedByCliError, match="supabase db push"):
        apply(conn, mdir)
    with pytest.raises(MigrationOwnedByCliError, match="supabase db push"):
        mark(conn, mdir, ["0001"], confirm=True)
    states = {r.version: r.state for r in status(conn, mdir)}
    assert states == {"0001": "cli-applied", "0002": "cli-pending"}
    assert "applied_migrations" not in _tables(conn)


def test_populated_table_survives_expand_migration(conn, mdir):
    apply(conn, mdir)
    assert conn.execute("select title, description from items").fetchall() == [("a", None)]


# ---- the released template migrations ------------------------------------------------

needs_supabase = pytest.mark.skipif(
    not SUPABASE_MIGRATIONS.is_dir(), reason="supabase/ is not part of this render"
)


@needs_supabase
def test_lint_numbering_contiguous_from_0001():
    versions = [m.version for m in discover(SUPABASE_MIGRATIONS)]
    assert versions[0] == "0001"
    assert versions == [f"{i:04d}" for i in range(1, len(versions) + 1)]


@needs_supabase
def test_lint_expand_only_and_idempotent_after_baseline():
    """Every migration after the 0001 baseline: expand-only and re-runnable."""
    for path in sorted(SUPABASE_MIGRATIONS.glob("*.sql*")):
        if path.name.startswith("0001_"):
            continue
        sql = "\n".join(
            line for line in path.read_text().splitlines() if not line.lstrip().startswith("--")
        ).lower()
        assert not re.search(r"\bdrop\b|\brename\b|alter\s+column\b[^;]*\btype\b", sql), path.name
        for stmt in filter(None, (s.strip() for s in sql.split(";"))):
            assert not re.search(r"\bnot\s+null\b(?![^;]*\bdefault\b)", stmt), path.name
            if re.match(r"(create|alter)\b", stmt):
                assert "if not exists" in stmt or "or replace" in stmt, f"{path.name}: {stmt}"


@needs_supabase
def test_released_migrations_are_unedited():
    for name, expected in RELEASED_SHA256.items():
        actual = hashlib.sha256((SUPABASE_MIGRATIONS / name).read_bytes()).hexdigest()
        assert actual == expected, f"{name} was edited after release; add a new migration"
