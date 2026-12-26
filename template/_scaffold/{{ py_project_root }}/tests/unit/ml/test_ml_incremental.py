"""Watermarked incremental ingest: advance only after the caller has written."""

from __future__ import annotations

import json
import sqlite3

import numpy as np
import pandas as pd
import pytest

from ml.ingest import (
    DataContractError,
    WatermarkCorruptError,
    WatermarkRegressionError,
    WatermarkStore,
    read_incremental,
)
from ml.schemas import ColumnContract, DataContract

CONTRACT = DataContract(
    columns=(
        ColumnContract(name="id", dtype="int64", nullable=False),
        ColumnContract(name="amount", dtype="float64", nullable=False),
    ),
    min_rows=1,
)


@pytest.fixture
def conn():
    c = sqlite3.connect(":memory:")
    c.execute("create table t (id integer, amount real)")
    c.executemany("insert into t values (?, ?)", [(i, float(i)) for i in range(1, 4)])
    c.commit()
    return c


def _reader(conn, cols="id, amount"):
    def read_since(mark):
        cur = conn.execute(
            f"select {cols} from t where id > ? order by id", (-1 if mark is None else mark,)
        )
        return pd.DataFrame(cur.fetchall(), columns=[d[0] for d in cur.description])

    return read_since


@pytest.fixture
def store(tmp_path):
    return WatermarkStore(tmp_path, "t")


def test_first_run_reads_all_and_commit_stores_max(conn, store):
    batch = read_incremental(_reader(conn), "id", store, CONTRACT)
    assert len(batch.frame) == 3 and batch.proposed_mark == 3 and batch.advanced
    assert store.load() is None  # read_incremental never saves
    store.commit(batch.proposed_mark)
    assert store.load() == 3


def test_rerun_with_no_new_rows_reads_nothing_and_file_untouched(conn, store):
    store.commit(read_incremental(_reader(conn), "id", store, CONTRACT).proposed_mark)
    before = store.path.read_bytes()
    batch = read_incremental(_reader(conn), "id", store, CONTRACT)
    assert batch.frame.empty and not batch.advanced
    assert store.path.read_bytes() == before


def test_new_rows_read_exactly_once(conn, store):
    store.commit(read_incremental(_reader(conn), "id", store, CONTRACT).proposed_mark)
    conn.executemany("insert into t values (?, ?)", [(4, 4.0), (5, 5.0)])
    batch = read_incremental(_reader(conn), "id", store, CONTRACT)
    assert list(batch.frame["id"]) == [4, 5]
    store.commit(batch.proposed_mark)
    assert read_incremental(_reader(conn), "id", store, CONTRACT).frame.empty


def test_failed_downstream_rereads_batch(conn, store):
    def run():
        read_incremental(_reader(conn), "id", store, CONTRACT)
        raise RuntimeError("downstream write failed")  # before commit

    with pytest.raises(RuntimeError):
        run()
    again = read_incremental(_reader(conn), "id", store, CONTRACT)
    assert len(again.frame) == 3


def test_contract_failure_leaves_mark(conn, store):
    store.save(1)
    conn.execute("update t set amount = NULL where id = 3")
    with pytest.raises(DataContractError):
        read_incremental(_reader(conn), "id", store, CONTRACT)
    assert store.load() == 1


def test_read_since_raising_leaves_mark(store):
    store.save(7)

    def boom(mark):
        raise OSError("source down")

    with pytest.raises(OSError):
        read_incremental(boom, "id", store, CONTRACT)
    assert store.load() == 7


def test_empty_batch_with_renamed_cursor_refused(conn, store):
    store.save(3)
    with pytest.raises(DataContractError):
        read_incremental(_reader(conn, "id as ident, amount"), "id", store, CONTRACT)


def test_empty_batch_with_wrong_schema_refused(conn, store):
    store.save(3)
    with pytest.raises(DataContractError):
        read_incremental(_reader(conn, "id"), "id", store, CONTRACT)


def test_save_failure_propagates_and_old_file_intact(store, monkeypatch):
    store.save(1)
    import os

    def boom(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError):
        store.save(2)
    monkeypatch.undo()
    assert store.load() == 1
    assert not list(store.directory.glob("*.tmp"))


def test_corrupt_file_raises_distinct_from_missing(store):
    assert store.load() is None
    store.path.write_text("")
    with pytest.raises(WatermarkCorruptError):
        store.load()
    store.path.write_text("{not json")
    with pytest.raises(WatermarkCorruptError):
        store.load()
    store.path.write_text(json.dumps({"other": 1}))
    with pytest.raises(WatermarkCorruptError):
        store.load()


def test_commit_refuses_regression(store):
    store.commit(200)
    with pytest.raises(WatermarkRegressionError):
        store.commit(150)
    assert store.load() == 200


def test_nan_cursor_refused(store):
    def read_since(mark):
        return pd.DataFrame({"id": [1.0, np.nan], "amount": [1.0, 2.0]})

    contract = DataContract(
        columns=(
            ColumnContract(name="id", dtype="float64"),
            ColumnContract(name="amount", dtype="float64"),
        ),
        min_rows=1,
    )
    with pytest.raises(DataContractError):
        read_incremental(read_since, "id", store, contract)


def test_timestamp_cursor_is_json_safe(store):
    def read_since(mark):
        return pd.DataFrame(
            {"id": pd.to_datetime(["2026-01-01", "2026-01-02"]), "amount": [1.0, 2.0]}
        )

    contract = DataContract(
        columns=(
            ColumnContract(name="id", dtype="datetime64[ns]"),
            ColumnContract(name="amount", dtype="float64"),
        ),
        min_rows=1,
    )
    batch = read_incremental(read_since, "id", store, contract)
    store.commit(batch.proposed_mark)
    assert store.load().startswith("2026-01-02")
