# columnar-transforms

Columnar layout, a tested SQL transform layer, an incremental model and an SCD2 snapshot,
all on DuckDB over synthetic data. No new dependency, no cloud warehouse.

```bash
uv run python runs/ml/columnar-transforms/src/run.py [--rows 200000] [--days 30]
uv run pytest runs/ml/columnar-transforms/tests -q
```

- `src/columnar.py`: hive-partitioned Parquet via `COPY ... PARTITION_BY`, a sqlite3 row store
  for the same rows, and `scan_stats`, which reads files, rows and projected columns from
  `EXPLAIN ANALYZE`. Counters, never seconds. It raises `ScanStatsParseError` if a counter is
  missing rather than defaulting.
- `sql/` and `src/sqlmodels.py`: staging then model views, run in filename order.
  `src/checks.py` holds the dbt-style tests (`not_null`, `unique`, `relationships`,
  `accepted_values`) as SQL returning offending rows. They are hand-rolled, not dbt.
- `sql/incremental/` and `incremental_load`: `MERGE INTO fct_events` from the batches that
  arrived since the stored watermark. The watermark is the batch id (arrival order), so a late
  event with an old timestamp is still loaded. The test compares incremental runs with an
  independent `QUALIFY` rebuild.
- `src/snapshot.py`: SCD2 in one transaction (close the changed row, insert the new one),
  NULL-safe, rejects duplicate source ids, rolls back on failure. Deleted source keys are not
  tracked.

Not shown: a cloud warehouse, a table format with a transaction log, streaming, dbt's DAG and
source freshness. Generated files go to `data/` (git-ignored).
