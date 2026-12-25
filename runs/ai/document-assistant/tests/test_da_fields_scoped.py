"""Slice 2, Step 3: the two scoped reads over `fields` (10 cases)."""

from __future__ import annotations

import inspect
from pathlib import Path
from typing import Any

import pytest
from document_assistant import stores
from document_assistant.ingest.extract import EXTRACTOR_VERSION
from document_assistant.query.session import SessionRefused, open_scoped_stores
from document_assistant.records import CompanyScope
from document_assistant.stores import (
    FIELD_NAMES,
    MAX_FIELD_DOCS,
    ScopedStores,
    Stores,
    StoreWriter,
)
from test_da_tenancy import TABLE_REF, _sql_problems

pytest_plugins = ["da_shared_fixtures"]
pytestmark = pytest.mark.usefixtures("_offline")

PKG = Path(__file__).resolve().parents[1] / "src" / "document_assistant"
EVERYTHING = ("0000-01-01", "9999-12-31")


def handle_for(db: Path, company: str) -> ScopedStores:
    return Stores(db)._for_scope(CompanyScope(company=company))


def planted_db(path: Path) -> Path:
    """c1: invoice a (2024-02-10), b (2024-05-01), c (low date), d (no date row), e (2023-12-31);
    c2: invoice x (2024-02-11)."""
    with StoreWriter(path) as w:

        def invoice(company: str, doc_id: str, date: str | None, *, low: bool = False) -> None:
            w.add_document(
                company=company,
                doc_id=doc_id,
                doc_type="invoice",
                path=f"{company}/invoice/{doc_id}.txt",
                raw_text="x",
            )
            w.add_field(
                company=company,
                doc_id=doc_id,
                name="supplier",
                value="Acme",
                raw="Acme",
                confidence=0.99,
                low_confidence=False,
                extractor_version=EXTRACTOR_VERSION,
            )
            if date is not None or low:
                w.add_field(
                    company=company,
                    doc_id=doc_id,
                    name="issue_date",
                    value=None if low else date,
                    raw=date,
                    confidence=0.3 if low else 0.99,
                    low_confidence=low,
                    extractor_version=EXTRACTOR_VERSION,
                )

        invoice("c1", "c1-invoice-a", "2024-02-10")
        invoice("c1", "c1-invoice-b", "2024-05-01")
        invoice("c1", "c1-invoice-c", "2024-03-03", low=True)
        invoice("c1", "c1-invoice-d", None)
        invoice("c1", "c1-invoice-e", "2023-12-31")
        invoice("c2", "c2-invoice-x", "2024-02-11")
    return path


@pytest.fixture
def planted(tmp_path: Path) -> Path:
    return planted_db(tmp_path / "planted.sqlite")


def test_case01_company_scope_on_a_quarter(planted: Path, ingested_seed0: Any) -> None:
    found = handle_for(planted, "c1").find_documents("invoice", "2024-01-01", "2024-03-31")
    assert [ref.doc_id for ref in found.in_period] == ["c1-invoice-a"]
    found2 = handle_for(planted, "c2").find_documents("invoice", "2024-01-01", "2024-03-31")
    assert [ref.doc_id for ref in found2.in_period] == ["c2-invoice-x"]
    assert found2.unplaced == []
    for company in ("c1", "c2", "c3"):
        found = handle_for(ingested_seed0.db, company).find_documents("invoice", *EVERYTHING)
        assert found.in_period and not found.unplaced
        assert all(ref.doc_id.startswith(f"{company}-") for ref in found.in_period)


def test_case02_foreign_doc_id_returns_nothing(planted: Path) -> None:
    assert handle_for(planted, "c1").get_fields(["c2-invoice-x"], ["supplier"]) == []
    assert len(handle_for(planted, "c2").get_fields(["c2-invoice-x"], ["supplier"])) == 1


def test_case03_find_in_range_and_low_date_unplaced(planted: Path) -> None:
    found = handle_for(planted, "c1").find_documents("invoice", "2024-01-01", "2024-12-31")
    assert [(r.doc_id, r.date) for r in found.in_period] == [
        ("c1-invoice-a", "2024-02-10"),
        ("c1-invoice-b", "2024-05-01"),
    ]
    assert "c1-invoice-c" in found.unplaced


def test_case04_missing_date_row_is_unplaced(planted: Path) -> None:
    found = handle_for(planted, "c1").find_documents("invoice", *EVERYTHING)
    assert sorted(found.unplaced) == ["c1-invoice-c", "c1-invoice-d"]
    assert len(found.in_period) == 3


def test_case05_eleven_ids_raise(planted: Path) -> None:
    handle = handle_for(planted, "c1")
    assert MAX_FIELD_DOCS == 10
    ids = [f"c1-invoice-{i}" for i in range(11)]
    with pytest.raises(ValueError):
        handle.get_fields(ids, ["supplier"])
    assert handle.get_fields(ids[:10], ["supplier"]) == []


def test_case06_name_outside_allow_list_raises(planted: Path) -> None:
    handle = handle_for(planted, "c1")
    for bad in ("line_items", "nope", ""):
        with pytest.raises(ValueError):
            handle.get_fields(["c1-invoice-a"], [bad])
    assert "line_items" not in FIELD_NAMES
    rows = handle.get_fields(["c1-invoice-a"], ["supplier", "issue_date"])
    assert [(r.name, r.value, r.low_confidence) for r in rows] == [
        ("issue_date", "2024-02-10", False),
        ("supplier", "Acme", False),
    ]


def test_case07_no_company_parameter() -> None:
    for name in ("find_documents", "get_fields"):
        params = set(inspect.signature(getattr(ScopedStores, name)).parameters)
        assert not params & {"company", "tenant", "scope"}


def test_case08_unreadable_scope_still_refuses(planted: Path) -> None:
    with pytest.raises(SessionRefused) as refused:
        open_scoped_stores(planted, None)  # type: ignore[arg-type]
    assert refused.value.reason == "scope_unreadable"
    with pytest.raises(stores.ScopeUnreadable):
        object.__new__(ScopedStores).find_documents("invoice", *EVERYTHING)


def test_case09_registration_scan_for_fields() -> None:
    assert _sql_problems((PKG / "stores.py").read_text("utf-8")) == []
    assert _sql_problems('Q = "SELECT * FROM fields WHERE company = ?"\n') == []
    assert _sql_problems('Q = "SELECT * FROM fields WHERE doc_id = ?"\n')
    planted_source = (PKG / "stores.py").read_text("utf-8") + (
        '\nQ = "SELECT * FROM fields WHERE company = ? OR 1 = 1 AND name = ? FROM fields"\n'
    )
    assert _sql_problems(planted_source)
    refs = [v for v in stores._STATEMENTS.values() if TABLE_REF.search(v)]
    assert any("fields" in v for v in refs)


def test_case10_statements_shape() -> None:
    for key in ("document_ids", "date_rows", "field_rows"):
        sql = stores._STATEMENTS[key]
        assert sql.count("company = ?") == 1, key
        assert "join" not in sql.lower(), key
