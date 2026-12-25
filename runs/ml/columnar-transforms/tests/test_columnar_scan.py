from __future__ import annotations

from pathlib import Path

import duckdb
import pytest

import columnar
from columnar import ScanStatsParseError, parse_scan_plan, scan_stats

N_DAYS = 8
N_ROWS = 4000


@pytest.fixture()
def laid_out(tmp_path: Path):
    con = duckdb.connect()
    con.execute("SET threads=1")
    columnar.make_events(con, N_ROWS, seed=1, n_days=N_DAYS)
    parquet = tmp_path / "events"
    glob = columnar.write_parquet(con, parquet)
    sqlite_path = columnar.write_sqlite(con, tmp_path / "events.sqlite")
    src = f"read_parquet('{glob}', hive_partitioning=true)"
    return con, parquet, sqlite_path, src


def test_one_file_per_partition_directory(laid_out) -> None:
    _, parquet, _, _ = laid_out
    dirs = [d for d in parquet.iterdir() if d.is_dir()]
    assert len(dirs) == N_DAYS
    assert all(len(list(d.glob("*.parquet"))) == 1 for d in dirs)


def test_partition_filter_reads_one_file(laid_out) -> None:
    con, _, _, src = laid_out
    stats = scan_stats(con, f"SELECT sum(amt) FROM {src} WHERE day = DATE '2024-01-03'")
    assert stats.files_read == 1
    assert stats.files_total == N_DAYS
    assert stats.rows_scanned == N_ROWS // N_DAYS


def test_unfiltered_scan_reads_every_file(laid_out) -> None:
    con, _, _, src = laid_out
    stats = scan_stats(con, f"SELECT sum(amt) FROM {src}")
    assert stats.files_read == N_DAYS
    assert stats.files_total is None  # no file filter, so the plan has no "x/y" line
    assert stats.rows_scanned == N_ROWS


def test_single_column_aggregate_projects_only_that_column(laid_out) -> None:
    con, _, _, src = laid_out
    stats = scan_stats(con, f"SELECT sum(amt) FROM {src}")
    assert stats.projections == {"amt"}


def test_select_star_projects_every_column(laid_out) -> None:
    con, _, _, src = laid_out
    stats = scan_stats(con, f"SELECT * FROM {src}")
    assert stats.projections == {"event_id", "user_id", "day", "amt", "kind"}


def test_parquet_is_smaller_than_the_row_store_for_the_same_rows(laid_out) -> None:
    _, parquet, sqlite_path, _ = laid_out
    assert columnar.bytes_on_disk(parquet) < columnar.bytes_on_disk(sqlite_path)


def test_same_rows_in_both_stores(laid_out) -> None:
    import sqlite3

    con, _, sqlite_path, _ = laid_out
    db = sqlite3.connect(sqlite_path)
    try:
        (n,) = db.execute("SELECT count(*) FROM events").fetchone()
    finally:
        db.close()
    assert n == con.execute("SELECT count(*) FROM events").fetchone()[0] == N_ROWS


def test_make_events_is_deterministic() -> None:
    a, b = duckdb.connect(), duckdb.connect()
    for c in (a, b):
        columnar.make_events(c, 200, seed=9, n_days=4)
    q = "SELECT * FROM events ORDER BY event_id"
    assert a.execute(q).fetchall() == b.execute(q).fetchall()


@pytest.mark.parametrize(
    "drop",
    ["Total Files Read", "Projections", "rows", "Table Scan"],
)
def test_missing_counter_raises_instead_of_defaulting(drop: str) -> None:
    plan = "\n".join(
        [
            "╭─ Table Scan ────╮",
            "│ Function: READ_PARQUET │",
            "│ Projections: amt │",
            "│ Total Files Read: 1 │",
            "│ 20 rows │",
            "╰─────╯",
        ]
    )
    assert parse_scan_plan(plan).projections == {"amt"}
    broken = plan.replace(drop, "XXXX") if drop != "rows" else plan.replace("20 rows", "")
    with pytest.raises(ScanStatsParseError):
        parse_scan_plan(broken)
