"""Print the scan report: partition and projection pruning on one synthetic dataset.

    uv run python runs/ml/columnar-transforms/src/run.py [--rows 200000] [--days 30] [--seed 0]

Output goes under runs/ml/columnar-transforms/data/ (git-ignored). The report is counters from
the DuckDB plan (files, rows, columns), never seconds. It makes no row-store versus
column-store scan claim: only the bytes on disk are compared, and those mix layout with
compression.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import duckdb

sys.path.append(str(Path(__file__).resolve().parent))

import columnar
from checks import accepted_values, not_null, relationships, unique
from sqlmodels import SQL_DIR, run_models

DATA = Path(__file__).resolve().parents[1] / "data"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--rows", type=int, default=200_000)
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--seed", type=int, default=0)
    args = ap.parse_args(argv)

    con = duckdb.connect()
    con.execute("SET threads=1")
    columnar.make_events(con, args.rows, args.seed, args.days)
    glob = columnar.write_parquet(con, DATA / "events")
    sqlite_path = columnar.write_sqlite(con, DATA / "events.sqlite")
    src = f"read_parquet('{glob}', hive_partitioning=true)"

    print(f"events: {args.rows} rows over {args.days} days (seed {args.seed})")
    queries = {
        "one day, one column": f"SELECT sum(amt) FROM {src} WHERE day = DATE '2024-01-03'",
        "all days, one column": f"SELECT sum(amt) FROM {src}",
        "all days, all columns": f"SELECT * FROM {src}",
    }
    for label, sql in queries.items():
        s = columnar.scan_stats(con, sql)
        total = s.files_total if s.files_total is not None else s.files_read
        print(
            f"  {label:<22} files {s.files_read}/{total}  rows {s.rows_scanned}  columns {sorted(s.projections)}"
        )
    print(
        f"bytes on disk: parquet {columnar.bytes_on_disk(DATA / 'events')}, "
        f"sqlite {columnar.bytes_on_disk(sqlite_path)} (layout and compression together)"
    )

    con.execute("CREATE TABLE raw_events AS SELECT * FROM events")
    con.execute(
        "CREATE TABLE raw_users AS SELECT DISTINCT user_id, 'user ' || user_id AS name FROM events"
    )
    print("models:", ", ".join(run_models(con, SQL_DIR)))
    results = {
        "not_null(amt)": not_null(con, "stg_events", "amt"),
        "unique(event_id)": unique(con, "stg_events", "event_id"),
        "relationships(user_id)": relationships(
            con, "stg_events", "user_id", "raw_users", "user_id"
        ),
        "accepted_values(kind)": accepted_values(con, "stg_events", "kind", list(columnar.KINDS)),
    }
    for name, rows in results.items():
        print(f"  {name:<24} {len(rows)} offending")
    return 0 if not any(results.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
