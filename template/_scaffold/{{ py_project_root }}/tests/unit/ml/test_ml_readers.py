"""Readers run the contract on what they read, and refuse before they trust."""

from __future__ import annotations

import sqlite3
import sys

import pandas as pd
import pytest

from ml.config import IngestSettings
from ml.ingest import (
    DataContractError,
    IngestRefused,
    IngestTooLargeError,
    read_csv_checked,
    read_parquet_checked,
    read_sql_checked,
)
from ml.schemas import ColumnContract, DataContract

CONTRACT = DataContract(
    columns=(
        ColumnContract(name="id", dtype="int64", nullable=False),
        ColumnContract(name="amount", dtype="float64"),
    ),
    min_rows=1,
)


def _settings(monkeypatch, tmp_path, dsn="sqlite://memory"):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ML_INGEST_DATABASE_DSN", dsn)
    return IngestSettings()


def test_csv_passes(tmp_path):
    p = tmp_path / "a.csv"
    p.write_text("id,amount\n1,2.5\n2,3.5\n")
    frame = read_csv_checked(p, CONTRACT, max_bytes=1000)
    assert len(frame) == 2


def test_csv_missing_column_raises(tmp_path):
    p = tmp_path / "a.csv"
    p.write_text("id\n1\n")
    with pytest.raises(DataContractError):
        read_csv_checked(p, CONTRACT, max_bytes=1000)


def test_csv_over_cap_refused_before_parsing(tmp_path, monkeypatch):
    p = tmp_path / "a.csv"
    p.write_text("id,amount\n1,2.5\n")

    def boom(*a, **k):
        raise AssertionError("parsed an over-cap file")

    monkeypatch.setattr(pd, "read_csv", boom)
    with pytest.raises(IngestTooLargeError):
        read_csv_checked(p, CONTRACT, max_bytes=5)


def test_header_only_csv_refused(tmp_path):
    p = tmp_path / "a.csv"
    p.write_text("id,amount\n")
    with pytest.raises((IngestRefused, DataContractError)):
        read_csv_checked(p, CONTRACT, max_bytes=1000)
    relaxed = DataContract(columns=CONTRACT.columns, min_rows=0)
    with pytest.raises(IngestRefused):
        read_csv_checked(p, relaxed, max_bytes=1000)
    assert read_csv_checked(p, relaxed, max_bytes=1000, allow_empty=True).empty


def test_header_only_csv_with_wrong_schema_refused_even_if_allowed(tmp_path):
    p = tmp_path / "a.csv"
    p.write_text("other\n")
    with pytest.raises(DataContractError):
        read_csv_checked(p, CONTRACT, max_bytes=1000, allow_empty=True)


def _conn_with_rows(n, nulls=False):
    conn = sqlite3.connect(":memory:")
    conn.execute("create table t (id integer, amount real)")
    conn.executemany(
        "insert into t values (?, ?)",
        [(None if nulls and i == 0 else i, float(i)) for i in range(n)],
    )
    conn.commit()
    return conn


def test_sql_passes(monkeypatch, tmp_path):
    s = _settings(monkeypatch, tmp_path)
    conn = _conn_with_rows(5)
    frame = read_sql_checked(
        lambda dsn: conn,
        "select id, amount from t where id >= ?",
        CONTRACT,
        s,
        max_rows=100,
        params=(2,),
    )
    assert list(frame["id"]) == [2, 3, 4]


def test_sql_null_in_non_nullable_fails_and_connection_closed(monkeypatch, tmp_path):
    s = _settings(monkeypatch, tmp_path)
    conn = _conn_with_rows(3, nulls=True)
    with pytest.raises(DataContractError):
        read_sql_checked(lambda dsn: conn, "select id, amount from t", CONTRACT, s, max_rows=10)
    with pytest.raises(sqlite3.ProgrammingError):
        conn.execute("select 1")


def test_sql_blank_dsn_never_calls_connect(monkeypatch, tmp_path):
    s = _settings(monkeypatch, tmp_path, dsn="  ")
    calls = []
    with pytest.raises(IngestRefused):
        read_sql_checked(lambda dsn: calls.append(dsn), "select 1", CONTRACT, s, max_rows=10)
    assert calls == []


def test_sql_row_cap_refused(monkeypatch, tmp_path):
    s = _settings(monkeypatch, tmp_path)
    conn = _conn_with_rows(10_000)
    with pytest.raises(IngestTooLargeError):
        read_sql_checked(lambda dsn: conn, "select id, amount from t", CONTRACT, s, max_rows=100)
    with pytest.raises(sqlite3.ProgrammingError):
        conn.execute("select 1")


def test_sql_connect_receives_dsn_from_settings(monkeypatch, tmp_path):
    s = _settings(monkeypatch, tmp_path, dsn="sqlite://x")
    seen = []
    conn = _conn_with_rows(2)

    def connect(dsn):
        seen.append(dsn)
        return conn

    read_sql_checked(connect, "select id, amount from t", CONTRACT, s, max_rows=10)
    assert seen == ["sqlite://x"]


def test_sql_format_paramstyle_passes_text_and_params_through(monkeypatch, tmp_path):
    """psycopg uses %s; the reader must not rewrite the query or the params."""
    s = _settings(monkeypatch, tmp_path)
    executed = []

    class Cur:
        description = (("id",), ("amount",))

        def execute(self, q, p):
            executed.append((q, p))

        _rows = [(1, 1.0)]  # noqa: RUF012 - test double

        def fetchmany(self, n):
            out, self._rows = self._rows, []
            return out

        def close(self):
            pass

    class Conn:
        def cursor(self):
            return Cur()

        def close(self):
            pass

    q = "select id, amount from t where id > %s and amount < %s"
    frame = read_sql_checked(lambda dsn: Conn(), q, CONTRACT, s, max_rows=10, params=[5, 9.5])
    assert executed == [(q, (5, 9.5))]
    assert len(frame) == 1


def test_parquet_without_pyarrow_gives_clear_error(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "pyarrow", None)
    with pytest.raises(IngestRefused, match="pyarrow"):
        read_parquet_checked(tmp_path / "x.parquet", CONTRACT, max_bytes=100)


def test_parquet_round_trip(tmp_path):
    pytest.importorskip("pyarrow")
    p = tmp_path / "a.parquet"
    pd.DataFrame({"id": [1, 2], "amount": [1.0, 2.0]}).to_parquet(p)
    assert len(read_parquet_checked(p, CONTRACT, max_bytes=100_000)) == 2
