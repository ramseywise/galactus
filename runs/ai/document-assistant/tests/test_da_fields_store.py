"""Slice 2, Step 2: schema v2, the `fields` table, the writer and the ingest wiring (16 cases)."""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from da_shared_fixtures import _ingest
from document_assistant import stores
from document_assistant.ingest import pipeline
from document_assistant.ingest.extract import CONFIDENCE_BAR, EXTRACTOR_VERSION
from document_assistant.query.session import SessionRefused, open_scoped_stores
from document_assistant.records import CompanyScope
from document_assistant.stores import StoreUnreadable, StoreWriter, check_store

pytest_plugins = ["da_shared_fixtures"]
pytestmark = pytest.mark.usefixtures("_offline")

REPORT = pipeline.REPORT_NAME


def rows(db: Path, sql: str, params: tuple[Any, ...] = ()) -> list[tuple[Any, ...]]:
    conn = sqlite3.connect(db)
    try:
        return conn.execute(sql, params).fetchall()
    finally:
        conn.close()


def small_store(path: Path, doc_type: str = "invoice") -> Path:
    """A v2 store with one document of `doc_type` (a contract carries a counterparty)."""
    with StoreWriter(path) as w:
        w.add_document(
            company="c1",
            doc_id="c1-doc-001",
            doc_type=doc_type,
            path="c1/x/c1-doc-001.txt",
            raw_text="x",
            counterparty="Acme" if doc_type == "contract" else None,
        )
    return path


def raw_insert(db: Path, *, value: str | None, confidence: float, low: int) -> None:
    conn = sqlite3.connect(db)
    try:
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute(
            stores._INSERT_FIELD,
            ("c1", "c1-doc-001", "supplier", value, "raw", confidence, low, EXTRACTOR_VERSION),
        )
        conn.commit()
    finally:
        conn.close()


def one_invoice_corpus(tmp_path: Path, data: bytes, name: str = "c1-invoice-001") -> Path:
    target = tmp_path / "corpus" / "c1" / "invoice" / f"{name}.txt"
    target.parent.mkdir(parents=True)
    target.write_bytes(data)
    return tmp_path / "corpus"


def ingest_one(tmp_path: Path, data: bytes) -> tuple[int, dict[str, Any], Path]:
    corpus = one_invoice_corpus(tmp_path, data)
    out = tmp_path / "out"
    out.mkdir()
    db = out / "da.sqlite"
    code = pipeline.main(["--corpus", str(corpus), "--db", str(db)])
    report = json.loads((out / REPORT).read_text("utf-8"))
    return code, report, db


@pytest.fixture(scope="module")
def base_invoice(corpus_seed0: Path) -> str:
    return (corpus_seed0 / "corpus" / "c1" / "invoice" / "c1-invoice-001.txt").read_text("utf-8")


def with_last_line(text: str, last: str, *, drop_items: bool = False) -> str:
    lines = text.rstrip("\n").split("\n")[:-1]
    if drop_items:
        lines = [ln for ln in lines if ln.count(";") != 2]
    return "\n".join([*lines, last]) + "\n"


def field_map(db: Path) -> dict[str, tuple[Any, ...]]:
    return {
        r[0]: r[1:] for r in rows(db, "SELECT name, value, confidence, low_confidence FROM fields")
    }


# --- cases 1 and 2 ---------------------------------------------------------------------------


def test_case01_field_row_counts(ingested_seed0: Any) -> None:
    by_type = dict(
        rows(
            ingested_seed0.db,
            "SELECT d.type, COUNT(*) FROM fields f JOIN documents d "
            "ON d.company = f.company AND d.doc_id = f.doc_id GROUP BY d.type",
        )
    )
    assert by_type == {"invoice": 840, "receipt": 720}
    assert rows(ingested_seed0.db, "SELECT COUNT(*) FROM fields") == [(1560,)]


def test_case02_report_counts_unchanged(ingested_seed0: Any) -> None:
    assert set(ingested_seed0.report["counts"]) == {
        "documents",
        "contract",
        "invoice",
        "receipt",
        "workbook",
        "other",
        "unclassified",
        "errors",
        "chunks",
    }
    counts = ingested_seed0.report["counts"]
    assert (counts["documents"], counts["invoice"], counts["receipt"], counts["errors"]) == (
        300,
        120,
        120,
        0,
    )


# --- cases 3, 4, 15, 16 ----------------------------------------------------------------------


def test_case03_low_confidence_with_value_rejected(tmp_path: Path) -> None:
    db = small_store(tmp_path / "s.sqlite")
    with pytest.raises(sqlite3.IntegrityError):
        raw_insert(db, value="Acme", confidence=0.3, low=1)


def test_case04_value_not_null_when_confident_required(tmp_path: Path) -> None:
    db = small_store(tmp_path / "s.sqlite")
    with pytest.raises(sqlite3.IntegrityError):
        raw_insert(db, value=None, confidence=0.99, low=0)


def test_case15_low_tied_to_the_bar_both_ways(tmp_path: Path) -> None:
    db = small_store(tmp_path / "s.sqlite")
    with pytest.raises(sqlite3.IntegrityError):
        raw_insert(db, value=None, confidence=0.95, low=1)
    with pytest.raises(sqlite3.IntegrityError):
        raw_insert(db, value="Acme", confidence=0.5, low=0)
    assert rows(db, "SELECT COUNT(*) FROM fields") == [(0,)]


def test_case16_schema_bar_equals_confidence_bar(tmp_path: Path) -> None:
    literals = re.findall(r"confidence < ([0-9.]+)", stores.SCHEMA)
    assert len(literals) == 1 and float(literals[0]) == CONFIDENCE_BAR
    db = small_store(tmp_path / "s.sqlite")
    raw_insert(db, value="Acme", confidence=0.99, low=0)
    assert rows(db, "SELECT confidence FROM fields") == [(0.99,)]


# --- case 5 ----------------------------------------------------------------------------------


def test_case05_add_field_on_contract_raises(tmp_path: Path) -> None:
    with pytest.raises(ValueError), StoreWriter(tmp_path / "s.sqlite") as w:
        w.add_document(
            company="c1",
            doc_id="c1-doc-001",
            doc_type="contract",
            path="c1/x/c1-doc-001.txt",
            raw_text="x",
            counterparty="Acme",
        )
        w.add_field(
            company="c1",
            doc_id="c1-doc-001",
            name="supplier",
            value="Acme",
            raw="Acme",
            confidence=0.99,
            low_confidence=False,
            extractor_version=EXTRACTOR_VERSION,
        )


# --- cases 6, 7, 10 --------------------------------------------------------------------------


def test_case06_v1_store_refused(tmp_path: Path) -> None:
    db = tmp_path / "v1.sqlite"
    conn = sqlite3.connect(db)
    conn.executescript(
        "CREATE TABLE documents (x); CREATE TABLE chunks (x); CREATE TABLE meta (key, value);"
        "INSERT INTO meta VALUES ('ingest_complete', '1'); PRAGMA user_version = 1;"
    )
    conn.close()
    with pytest.raises(StoreUnreadable):
        check_store(db)
    with pytest.raises(SessionRefused) as refused:
        open_scoped_stores(db, CompanyScope(company="c1"))
    assert refused.value.reason == "store_unreadable"


def test_case07_store_without_fields_table_refused(tmp_path: Path) -> None:
    db = small_store(tmp_path / "s.sqlite")
    conn = sqlite3.connect(db)
    conn.execute("DROP TABLE fields")
    conn.commit()
    conn.close()
    with pytest.raises(StoreUnreadable):
        check_store(db)
    with pytest.raises(SessionRefused) as refused:
        open_scoped_stores(db, CompanyScope(company="c1"))
    assert refused.value.reason == "store_unreadable"


def test_case10_fresh_store_version(tmp_path: Path) -> None:
    db = small_store(tmp_path / "s.sqlite")
    assert rows(db, "PRAGMA user_version") == [(stores.SCHEMA_VERSION,)]
    assert stores.SCHEMA_VERSION == 2


# --- cases 8 and 9 ---------------------------------------------------------------------------


def test_case08_reingest_is_deterministic(
    corpus_seed0: Path, ingested_seed0: Any, tmp_path: Path
) -> None:
    again = _ingest(corpus_seed0, tmp_path)
    sql = "SELECT * FROM fields ORDER BY company, doc_id, name"
    assert again.exit_code == 0
    assert rows(again.db, sql) == rows(ingested_seed0.db, sql)


def test_case09_every_row_carries_the_extractor_version(ingested_seed0: Any) -> None:
    versions = rows(ingested_seed0.db, "SELECT DISTINCT extractor_version FROM fields")
    assert versions == [(EXTRACTOR_VERSION,)]


# --- cases 11 to 14 --------------------------------------------------------------------------


def test_case11_malformed_total_stored_low(base_invoice: str, tmp_path: Path) -> None:
    malformed = with_last_line(base_invoice, "Total: 1234,50 EUR")
    code, report, db = ingest_one(tmp_path / "a", malformed.encode())
    assert code == 0 and report["errors"] == [] and report["counts"]["invoice"] == 1
    fields = field_map(db)
    assert fields["total_minor"][0] is None and fields["total_minor"][2] == 1

    no_items = with_last_line(base_invoice, "Total: 12.00 EUR", drop_items=True)
    code, report, db = ingest_one(tmp_path / "c", no_items.encode())
    assert code == 0 and report["counts"]["invoice"] == 1
    fields = field_map(db)
    assert fields["line_items"][2] == 1 and fields["total_minor"][2] == 1

    no_total = "\n".join(base_invoice.rstrip("\n").split("\n")[:-1]) + "\n"
    code, report, db = ingest_one(tmp_path / "b", no_total.encode())
    assert code == 6 and report["counts"]["documents"] == 0
    assert [e["reason"] for e in report["errors"]] == ["unreadable"]


def test_case12_crlf(base_invoice: str, tmp_path: Path) -> None:
    malformed = with_last_line(base_invoice, "Total: 1234,50 EUR").replace("\n", "\r\n")
    code, report, db = ingest_one(tmp_path / "a", malformed.encode())
    assert code == 0 and report["errors"] == []
    assert field_map(db)["total_minor"][2] == 1

    clean = base_invoice.replace("\n", "\r\n")
    code, report, db = ingest_one(tmp_path / "b", clean.encode())
    assert code == 0
    assert all(low == 0 for _, _, low in field_map(db).values())


def test_case13_trailing_space_stored_low(base_invoice: str, tmp_path: Path) -> None:
    text = with_last_line(base_invoice, "Total: 12.00 EUR ")
    code, report, db = ingest_one(tmp_path, text.encode())
    assert code == 0 and report["errors"] == []
    assert field_map(db)["total_minor"][2] == 1


def test_case14_case_and_leading_space_stay_unreadable(base_invoice: str, tmp_path: Path) -> None:
    for n, last in enumerate(["total: 12.00 EUR", " Total: 12.00 EUR"]):
        text = with_last_line(base_invoice, last)
        code, report, _ = ingest_one(tmp_path / str(n), text.encode())
        assert code == 6 and report["counts"]["documents"] == 0
        assert [e["reason"] for e in report["errors"]] == ["unreadable"]
