from __future__ import annotations

from datetime import datetime, timedelta

import duckdb
import pytest
from snapshot import snapshot_table
from sqlmodels import ensure_incremental_tables, incremental_load

T0 = datetime(2024, 1, 1, 12, 0)


def _ts(minutes: int) -> datetime:
    return T0 + timedelta(minutes=minutes)


# (batch_id, event_id, event_ts, amt, kind)
BATCHES = {
    1: [
        (1, 1, _ts(10), 10.0, "view"),
        (1, 2, _ts(11), 20.0, "buy"),
        (1, 3, _ts(12), 30.0, None),
        (1, 4, _ts(13), 40.0, "click"),
    ],
    # 5 is new; 2 is re-delivered with a new amount (MATCHED path).
    2: [(2, 5, _ts(20), 50.0, "buy"), (2, 2, _ts(11), 25.0, "buy")],
    # 6 is a LATE event: its event_ts is older than anything loaded, but it arrives last.
    # 3 goes NULL -> 'gold' (NULL-safe change); 2 changes again; 5 is re-delivered unchanged.
    3: [
        (3, 6, _ts(1), 60.0, "view"),
        (3, 3, _ts(12), 30.0, "gold"),
        (3, 2, _ts(11), 26.0, "buy"),
        (3, 5, _ts(20), 50.0, "buy"),
    ],
}

REBUILD = (
    "SELECT event_id, event_ts, amt, kind FROM src_batches "
    "QUALIFY row_number() OVER (PARTITION BY event_id ORDER BY batch_id DESC) = 1"
)


def _con() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    ensure_incremental_tables(con)
    return con


def _arrive(con: duckdb.DuckDBPyConnection, batch: int) -> None:
    con.executemany("INSERT INTO src_batches VALUES (?, ?, ?, ?, ?)", BATCHES[batch])


def _same_as_rebuild(con: duckdb.DuckDBPyConnection) -> bool:
    a = con.execute(f"SELECT * FROM fct_events EXCEPT ({REBUILD})").fetchall()
    b = con.execute(f"({REBUILD}) EXCEPT SELECT * FROM fct_events").fetchall()
    return a == [] and b == []


def _state(con: duckdb.DuckDBPyConnection) -> list[tuple]:
    return con.execute("SELECT * FROM fct_events ORDER BY event_id").fetchall()


# ---- incremental --------------------------------------------------------------------------


def test_incremental_runs_equal_one_full_rebuild() -> None:
    con = _con()
    results = []
    for b in (1, 2, 3):
        _arrive(con, b)
        results.append(incremental_load(con))
    assert _same_as_rebuild(con)
    assert con.execute("SELECT count(*) FROM fct_events").fetchone()[0] == 6  # late event 6 is in
    assert sum(r.updated for r in results) >= 1  # the MATCHED path ran, not just inserts
    assert [r.inserted for r in results] == [4, 1, 1]
    assert [r.updated for r in results] == [
        0,
        1,
        2,
    ]  # batch 3: ids 3 (NULL->gold) and 2; id 5 unchanged


def test_all_batches_in_one_run_equal_the_rebuild() -> None:
    con = _con()
    for b in (1, 2, 3):
        _arrive(con, b)
    result = incremental_load(con)  # one run sees duplicate keys across batches; latest wins
    assert result.batches == 3 and result.watermark == 3
    assert _same_as_rebuild(con)


def test_late_event_with_old_event_ts_is_loaded() -> None:
    con = _con()
    _arrive(con, 1)
    _arrive(con, 2)
    incremental_load(con)
    _arrive(con, 3)
    incremental_load(con)
    assert con.execute("SELECT amt FROM fct_events WHERE event_id = 6").fetchall() == [(60.0,)]


def test_watermark_stops_a_second_run_from_reading_old_batches() -> None:
    con = _con()
    _arrive(con, 1)
    assert incremental_load(con).batches == 1
    idle = incremental_load(con)
    assert (idle.batches, idle.inserted, idle.updated, idle.watermark) == (0, 0, 0, 1)


def test_null_to_value_is_a_change() -> None:
    con = _con()
    _arrive(con, 1)
    _arrive(con, 3)
    con.execute("DELETE FROM src_batches WHERE batch_id = 3 AND event_id <> 3")
    incremental_load(con)
    assert con.execute("SELECT kind FROM fct_events WHERE event_id = 3").fetchall() == [("gold",)]


def test_forced_replay_changes_nothing_and_keeps_ids_unique() -> None:
    con = _con()
    _arrive(con, 1)
    _arrive(con, 2)
    incremental_load(con)
    before = _state(con)
    replay = incremental_load(con, force_batch=2)  # bypasses the watermark
    assert (replay.inserted, replay.updated) == (0, 0)
    assert _state(con) == before
    assert (
        con.execute("SELECT count(*) - count(DISTINCT event_id) FROM fct_events").fetchone()[0] == 0
    )
    assert replay.watermark == 2  # a replay does not move the watermark
    assert _same_as_rebuild(con)  # only batches 1 and 2 have arrived, so this is their rebuild


# ---- snapshot -----------------------------------------------------------------------------


def _customers(con: duckdb.DuckDBPyConnection, rows: list[tuple]) -> None:
    con.execute("CREATE OR REPLACE TABLE customers (id INTEGER, tier VARCHAR)")
    con.executemany("INSERT INTO customers VALUES (?, ?)", rows)


def _snap(con: duckdb.DuckDBPyConnection) -> list[tuple]:
    return con.execute("SELECT * FROM snap ORDER BY id, valid_from").fetchall()


def _fold(con: duckdb.DuckDBPyConnection, minute: int, **kw) -> None:
    snapshot_table(con, "customers", "snap", "id", ["tier"], _ts(minute), **kw)


def test_snapshot_history_survives_an_overwrite() -> None:
    con = duckdb.connect()
    _customers(con, [(1, "silver"), (2, "silver")])
    _fold(con, 0)
    _customers(con, [(1, "gold"), (2, "silver")])  # the source forgets that 1 was silver
    _fold(con, 5)
    assert _snap(con) == [
        (1, "silver", _ts(0), _ts(5), False),
        (1, "gold", _ts(5), None, True),
        (2, "silver", _ts(0), None, True),
    ]


def test_snapshot_has_exactly_one_current_row_per_id() -> None:
    con = duckdb.connect()
    tiers = ["a", "b", "a", "c"]
    for i, t in enumerate(tiers):
        _customers(con, [(1, t), (2, "x")])
        _fold(con, i)
    one = con.execute(
        "SELECT id, count(*) FROM snap WHERE is_current GROUP BY id ORDER BY id"
    ).fetchall()
    assert one == [(1, 1), (2, 1)]
    assert con.execute("SELECT count(*) FROM snap WHERE id = 1").fetchone()[0] == 4


def test_unchanged_rows_are_not_duplicated() -> None:
    con = duckdb.connect()
    _customers(con, [(1, "silver"), (2, "gold")])
    _fold(con, 0)
    before = _snap(con)
    _fold(con, 9)
    _fold(con, 10)
    assert _snap(con) == before


def test_null_to_value_closes_history() -> None:
    con = duckdb.connect()
    _customers(con, [(1, None)])
    _fold(con, 0)
    _customers(con, [(1, "gold")])
    _fold(con, 3)
    assert _snap(con) == [(1, None, _ts(0), _ts(3), False), (1, "gold", _ts(3), None, True)]
    _customers(con, [(1, None)])  # and back to NULL
    _fold(con, 4)
    assert [r[4] for r in _snap(con)] == [False, False, True]


def test_duplicate_source_ids_raise_and_leave_the_snapshot_unchanged() -> None:
    con = duckdb.connect()
    _customers(con, [(1, "silver")])
    _fold(con, 0)
    before = _snap(con)
    _customers(con, [(1, "gold"), (1, "bronze")])
    with pytest.raises(ValueError, match="duplicate id"):
        _fold(con, 1)
    assert _snap(con) == before


def test_failure_between_close_and_insert_rolls_back() -> None:
    con = duckdb.connect()
    _customers(con, [(1, "silver"), (2, "silver")])
    _fold(con, 0)
    before = _snap(con)
    _customers(con, [(1, "gold"), (2, "silver"), (3, "new")])

    def boom() -> None:
        raise RuntimeError("injected")

    with pytest.raises(RuntimeError, match="injected"):
        _fold(con, 5, _between=boom)
    assert _snap(con) == before  # the close-out UPDATE was undone
    _fold(con, 6)  # and the same fold succeeds afterwards
    assert [r for r in _snap(con) if r[4]] == [
        (1, "gold", _ts(6), None, True),
        (2, "silver", _ts(0), None, True),
        (3, "new", _ts(6), None, True),
    ]
