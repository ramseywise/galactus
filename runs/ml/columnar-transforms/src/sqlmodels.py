"""SQL model layer: ordered views, and one incremental model.

Views: `run_models` executes every top-level `*.sql` in a directory in filename order, each
a `CREATE OR REPLACE VIEW`. Incremental: `src_batches` is the append-only arrival log, and
`fct_events` is upserted from the batches that arrived since the last run.

The watermark is the load sequence (`batch_id`), not event time. A late event (old
`event_ts`, new batch) is therefore still loaded, which an `event_ts > max(event_ts)` filter
would silently drop.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import duckdb

SQL_DIR = Path(__file__).resolve().parents[1] / "sql"
INCREMENTAL_DIR = SQL_DIR / "incremental"


def run_models(con: duckdb.DuckDBPyConnection, sql_dir: Path = SQL_DIR) -> list[str]:
    """Run each `*.sql` directly under `sql_dir` in filename order; return the names run."""
    ran: list[str] = []
    for path in sorted(sql_dir.glob("*.sql")):
        con.execute(path.read_text())
        ran.append(path.name)
    return ran


def ensure_incremental_tables(con: duckdb.DuckDBPyConnection) -> None:
    con.execute(
        "CREATE TABLE IF NOT EXISTS src_batches (batch_id INTEGER, event_id BIGINT, "
        "event_ts TIMESTAMP, amt DOUBLE, kind VARCHAR)"
    )
    con.execute(
        "CREATE TABLE IF NOT EXISTS fct_events (event_id BIGINT, event_ts TIMESTAMP, "
        "amt DOUBLE, kind VARCHAR)"
    )
    con.execute("CREATE TABLE IF NOT EXISTS _watermark (last_batch_id INTEGER)")
    if con.execute("SELECT count(*) FROM _watermark").fetchone()[0] == 0:
        con.execute("INSERT INTO _watermark VALUES (-1)")


@dataclass(frozen=True)
class LoadResult:
    batches: int  # distinct batches read
    inserted: int  # rows that took the NOT MATCHED path
    updated: int  # rows that took the MATCHED path with a changed value
    watermark: int


def incremental_load(
    con: duckdb.DuckDBPyConnection,
    sql_dir: Path = INCREMENTAL_DIR,
    *,
    force_batch: int | None = None,
) -> LoadResult:
    """Load batches with `batch_id` above the stored watermark into `fct_events`.

    `force_batch=n` ignores the watermark and re-merges batch n alone, without moving the
    watermark: it exists to prove a replay is harmless. Replaying an old batch after a newer
    batch changed the same key would put the old value back; replay the latest batch only.
    """
    ensure_incremental_tables(con)
    wm = con.execute("SELECT max(last_batch_id) FROM _watermark").fetchone()[0]
    where = f"batch_id = {int(force_batch)}" if force_batch is not None else f"batch_id > {int(wm)}"
    con.execute(
        "CREATE OR REPLACE TEMP VIEW new_rows AS "
        "SELECT event_id, event_ts, amt, kind FROM src_batches "
        f"WHERE {where} "
        "QUALIFY row_number() OVER (PARTITION BY event_id ORDER BY batch_id DESC) = 1"
    )
    batches, newest = con.execute(
        f"SELECT count(DISTINCT batch_id), max(batch_id) FROM src_batches WHERE {where}"
    ).fetchone()
    inserted = con.execute(
        "SELECT count(*) FROM new_rows s WHERE NOT EXISTS (SELECT 1 FROM fct_events t WHERE t.event_id = s.event_id)"
    ).fetchone()[0]
    updated = con.execute(
        "SELECT count(*) FROM new_rows s JOIN fct_events t USING (event_id) WHERE "
        "t.event_ts IS DISTINCT FROM s.event_ts OR t.amt IS DISTINCT FROM s.amt OR t.kind IS DISTINCT FROM s.kind"
    ).fetchone()[0]
    con.execute((sql_dir / "merge_fct_events.sql").read_text())
    if force_batch is None and newest is not None:
        con.execute("UPDATE _watermark SET last_batch_id = ?", [newest])
        wm = newest
    return LoadResult(batches, inserted, updated, int(wm))
