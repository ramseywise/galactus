"""Columnar layout against a row store, with scan cost read from the DuckDB query plan.

Scan cost is counted (files, rows, projected columns), never timed: counters are
deterministic, seconds are not. `scan_stats` parses `EXPLAIN ANALYZE` text in one place and
raises when a counter it needs is missing, so a DuckDB version that changes the format fails
loudly instead of returning a default.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path

import duckdb

KINDS = ("view", "click", "buy", "refund")


class ScanStatsParseError(RuntimeError):
    """An `EXPLAIN ANALYZE` counter this module needs was not in the plan text."""


@dataclass(frozen=True)
class ScanStats:
    files_read: int
    files_total: int | None  # None: no file filter fired, so the plan prints no "x/y" line
    projections: frozenset[str]
    rows_scanned: int


def make_events(con: duckdb.DuckDBPyConnection, n: int, seed: int = 0, n_days: int = 10) -> None:
    """Create table `events` (event_id, user_id, day, amt, kind), deterministic in (n, seed)."""
    kinds = ", ".join(f"'{k}'" for k in KINDS)
    con.execute(
        f"""
        CREATE OR REPLACE TABLE events AS
        SELECT i AS event_id,
               (hash(i * 3 + {int(seed)}) % 500)::INTEGER AS user_id,
               DATE '2024-01-01' + (i % {int(n_days)})::INTEGER AS day,
               round((hash(i * 5 + {int(seed)}) % 100000) / 100.0, 2) AS amt,
               [{kinds}][1 + (hash(i * 7 + {int(seed)}) % {len(KINDS)})::INTEGER] AS kind
        FROM range({int(n)}) t(i)
        """
    )


def write_parquet(con: duckdb.DuckDBPyConnection, directory: Path) -> Path:
    """Write `events` as hive-partitioned Parquet (one directory per day). Returns the glob."""
    directory.mkdir(parents=True, exist_ok=True)
    con.execute(
        "COPY events TO ? (FORMAT parquet, PARTITION_BY (day), OVERWRITE_OR_IGNORE)",
        [str(directory)],
    )
    return directory / "**" / "*.parquet"


def write_sqlite(con: duckdb.DuckDBPyConnection, path: Path) -> Path:
    """Write the same rows to a sqlite3 file, the row-store reference."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.unlink(missing_ok=True)
    rows = [
        (e, u, str(d), a, k)
        for e, u, d, a, k in con.execute("SELECT * FROM events ORDER BY event_id").fetchall()
    ]
    db = sqlite3.connect(path)
    try:
        db.execute(
            "CREATE TABLE events (event_id INTEGER, user_id INTEGER, day TEXT, amt REAL, kind TEXT)"
        )
        db.executemany("INSERT INTO events VALUES (?, ?, ?, ?, ?)", rows)
        db.commit()
    finally:
        db.close()
    return path


def bytes_on_disk(path: Path) -> int:
    """Total size of a file, or of every file under a directory."""
    if path.is_file():
        return path.stat().st_size
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())


def _scan_box(lines: list[str]) -> list[str]:
    start = next((i for i, ln in enumerate(lines) if "Table Scan" in ln), None)
    if start is None:
        raise ScanStatsParseError("no 'Table Scan' operator in the plan")
    box: list[str] = []
    for ln in lines[start + 1 :]:
        if ln.lstrip().startswith("╰"):
            break
        box.append(ln.strip().strip("│").strip())
    return box


def _field(box: list[str], name: str) -> str:
    for ln in box:
        if ln.startswith(name + ":"):
            return ln[len(name) + 1 :].strip()
    raise ScanStatsParseError(f"no '{name}' line in the Table Scan operator")


def parse_scan_plan(plan: str) -> ScanStats:
    box = _scan_box(plan.splitlines())
    files_read = int(_field(box, "Total Files Read").replace(",", ""))
    # Projections may wrap over several lines: take the value, then lines until the next "key:".
    _field(box, "Projections")  # raises if absent
    i = next(i for i, ln in enumerate(box) if ln.startswith("Projections:"))
    cols = [box[i].split(":", 1)[1].strip()]
    for ln in box[i + 1 :]:
        if ":" in ln or re.search(r"\brows\b", ln):
            break
        cols.append(ln)
    projections = frozenset(c.strip() for part in cols for c in part.split(",") if c.strip())
    if not projections:
        raise ScanStatsParseError("'Projections' line is empty")
    rows = next(
        (re.match(r"([\d,]+) rows?\b", ln) for ln in box if re.match(r"[\d,]+ rows?\b", ln)), None
    )
    if rows is None:
        raise ScanStatsParseError("no row count in the Table Scan operator")
    files_total = None
    scanning = next((ln for ln in box if ln.startswith("Scanning Files:")), None)
    if scanning is not None:
        m = re.fullmatch(r"Scanning Files:\s*(\d+)\s*/\s*(\d+)", scanning)
        if m is None:
            raise ScanStatsParseError(f"unreadable 'Scanning Files' line: {scanning!r}")
        files_total = int(m.group(2))
    return ScanStats(files_read, files_total, projections, int(rows.group(1).replace(",", "")))


def scan_stats(con: duckdb.DuckDBPyConnection, sql: str) -> ScanStats:
    """Run `EXPLAIN ANALYZE <sql>` and return the scan counters of its Table Scan."""
    plan = "\n".join(str(r[1]) for r in con.execute("EXPLAIN ANALYZE " + sql).fetchall())
    return parse_scan_plan(plan)
