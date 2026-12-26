"""Slice 2, Step 1: the rule-based extractor (18 cases)."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

from document_assistant.ingest.extract import (
    CONFIDENCE_BAR,
    EXTRACTOR_VERSION,
    FIELD_LABELS,
    FieldValue,
    extract_fields,
)

CORPUS_DIR = Path(__file__).resolve().parents[1] / "evals" / "corpus"


def _wording(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"da_extract_{name}", CORPUS_DIR / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ITEMS = [("consulting hours", 2, 5000), ("monitor stand", 1, 2550)]  # total 12550


def _item_lines(items: list[tuple[str, int, int]] | None = None) -> list[str]:
    return [f"{d}; {q}; {p // 100}.{p % 100:02d}" for d, q, p in items or ITEMS]


def invoice(
    lang: str = "en",
    *,
    number: str = "INV-0001",
    supplier: str | None = "Acme Corp",
    issue: str = "2024-07-10",
    due: str = "2024-08-10",
    currency: str = "EUR",
    total: str | None = "125.50",
    items: list[str] | None = None,
    crlf: bool = False,
    supplier_label: str | None = None,
) -> str:
    en = lang == "en"
    labels = (
        ["Invoice number", "Supplier", "Issue date", "Due date", "Currency"]
        if en
        else ["Numéro de facture", "Fournisseur", "Date d'émission", "Date d'échéance", "Devise"]
    )
    lines = ["INVOICE" if en else "FACTURE"]
    head = [number, supplier, issue, due, currency]
    for index, (label, value) in enumerate(zip(labels, head, strict=True)):
        if index == 1:
            if supplier is None:
                continue
            label = supplier_label or label
        lines.append(f"{label}: {value}")
    lines += ["", *(items if items is not None else _item_lines()), ""]
    if total is not None:
        lines.append(f"Total: {total} EUR")
    text = "\n".join(lines) + "\n"
    return text.replace("\n", "\r\n") if crlf else text


def receipt(
    lang: str = "en",
    *,
    merchant: str = "Cafe Nord",
    day: str = "2024-07-10",
    currency: str = "EUR",
    paid_by: str = "card",
    total: str = "125.50",
) -> str:
    en = lang == "en"
    labels = (
        ["Merchant", "Date", "Currency", "Paid by"]
        if en
        else ["Commerçant", "Date", "Devise", "Payé par"]
    )
    values = [merchant, day, currency, paid_by]
    lines = ["RECEIPT" if en else "REÇU"]
    lines += [f"{label}: {value}" for label, value in zip(labels, values, strict=True)]
    lines += ["", *_item_lines(), "", f"Total: {total} EUR"]
    return "\n".join(lines) + "\n"


def by_name(fields: list[FieldValue]) -> dict[str, FieldValue]:
    return {f.name: f for f in fields}


INVOICE_NAMES = [
    "invoice_number",
    "supplier",
    "issue_date",
    "due_date",
    "currency",
    "total_minor",
    "line_items",
]
RECEIPT_NAMES = ["merchant", "date", "currency", "paid_by", "total_minor", "line_items"]


def _clean(fields: list[FieldValue], names: list[str]) -> None:
    assert [f.name for f in fields] == names
    assert not any(f.low_confidence for f in fields)
    assert all(f.value is not None and f.confidence == 0.99 for f in fields)
    assert {f.extractor_version for f in fields} == {"rules-1"}


def _low_names(fields: list[FieldValue]) -> set[str]:
    return {f.name for f in fields if f.low_confidence}


def _unchanged(clean: list[FieldValue], got: list[FieldValue], low: set[str]) -> None:
    clean_by, got_by = by_name(clean), by_name(got)
    for name, field in got_by.items():
        if name not in low:
            assert field == clean_by[name], name


def test_case01_clean_en_invoice() -> None:
    _clean(extract_fields("invoice", invoice("en")), INVOICE_NAMES)
    en = _wording("wording_en")
    labels = en.LABELS["invoice"]
    assert FIELD_LABELS["invoice_number"][0] == labels[0]
    assert FIELD_LABELS["supplier"][0] == labels[1]
    assert FIELD_LABELS["issue_date"][0] == labels[2]
    assert FIELD_LABELS["due_date"][0] == labels[3]
    assert FIELD_LABELS["currency"][0] == labels[4]
    values = by_name(extract_fields("invoice", invoice("en")))
    assert values["total_minor"].value == "12550"
    assert values["supplier"].value == "Acme Corp"
    assert EXTRACTOR_VERSION == "rules-1"


def test_case02_clean_fr_invoice() -> None:
    _clean(extract_fields("invoice", invoice("fr")), INVOICE_NAMES)
    fr = _wording("wording_fr")
    labels = fr.LABELS["invoice"]
    assert FIELD_LABELS["invoice_number"][1] == labels[0]
    assert FIELD_LABELS["supplier"][1] == labels[1]
    assert FIELD_LABELS["issue_date"][1] == labels[2]
    assert FIELD_LABELS["due_date"][1] == labels[3]
    assert FIELD_LABELS["currency"][1] == labels[4]


def test_case03_clean_en_receipt() -> None:
    _clean(extract_fields("receipt", receipt("en")), RECEIPT_NAMES)
    labels = _wording("wording_en").LABELS["receipt"]
    assert [FIELD_LABELS[n][0] for n in ("merchant", "date", "currency", "paid_by")] == labels


def test_case04_clean_fr_receipt() -> None:
    _clean(extract_fields("receipt", receipt("fr")), RECEIPT_NAMES)
    labels = _wording("wording_fr").LABELS["receipt"]
    assert [FIELD_LABELS[n][1] for n in ("merchant", "date", "currency", "paid_by")] == labels


def test_case05_receipt_date_label_read_once() -> None:
    assert FIELD_LABELS["date"][0] == FIELD_LABELS["date"][1] == "Date"
    for lang in ("en", "fr"):
        date_field = by_name(extract_fields("receipt", receipt(lang)))["date"]
        assert not date_field.low_confidence
        assert date_field.value == "2024-07-10"


def test_case06_total_off_by_one_cent() -> None:
    clean = extract_fields("invoice", invoice())
    got = extract_fields("invoice", invoice(total="125.51"))
    assert _low_names(got) == {"total_minor"}
    assert by_name(got)["total_minor"].value is None
    _unchanged(clean, got, {"total_minor"})


def test_case07_impossible_issue_date() -> None:
    got = extract_fields("invoice", invoice(issue="2024-02-30"))
    assert _low_names(got) == {"issue_date", "due_date"}
    _unchanged(extract_fields("invoice", invoice()), got, {"issue_date", "due_date"})


def test_case08_due_before_issue() -> None:
    got = extract_fields("invoice", invoice(issue="2024-07-10", due="1999-01-01"))
    assert _low_names(got) == {"issue_date", "due_date"}


def test_case09_comma_price_makes_items_and_total_low() -> None:
    got = extract_fields("invoice", invoice(items=["consulting hours; 2; 50,00"]))
    assert _low_names(got) == {"line_items", "total_minor"}
    _unchanged(extract_fields("invoice", invoice()), got, {"line_items", "total_minor"})


def test_case10_missing_supplier_line() -> None:
    got = by_name(extract_fields("invoice", invoice(supplier=None)))
    assert got["supplier"].low_confidence
    assert got["supplier"].confidence == 0.0
    assert got["supplier"].raw is None and got["supplier"].value is None
    assert {n for n, f in got.items() if f.low_confidence} == {"supplier"}
    blank = by_name(extract_fields("invoice", invoice(supplier="")))
    assert blank["supplier"].low_confidence and blank["supplier"].value is None


def test_case11_duplicate_supplier_lines() -> None:
    text = invoice().replace("Supplier: Acme Corp\n", "Supplier: Acme Corp\nSupplier: Other Co\n")
    got = extract_fields("invoice", text)
    assert _low_names(got) == {"supplier"}


def test_case12_currency_usd() -> None:
    got = extract_fields("invoice", invoice(currency="USD"))
    assert _low_names(got) == {"currency"}
    got_r = extract_fields("receipt", receipt(currency="USD"))
    assert _low_names(got_r) == {"currency"}


def test_case13_empty_and_title_only() -> None:
    for text in ("", "INVOICE\n", "\n\n"):
        for doc_type, names in (("invoice", INVOICE_NAMES), ("receipt", RECEIPT_NAMES)):
            got = extract_fields(doc_type, text)
            assert [f.name for f in got] == names
            assert all(f.low_confidence and f.value is None for f in got)
    assert extract_fields("contract", "x") == []


def test_case14_low_means_no_value_and_under_the_bar() -> None:
    texts = [
        invoice(),
        invoice(total="125.51"),
        invoice(issue="2024-02-30"),
        invoice(items=["a; 1; 1,00"]),
        invoice(supplier=None),
        invoice(currency="USD"),
        invoice(total="1234,50"),
        "",
        "INVOICE\n",
    ]
    for text in texts:
        for field in extract_fields("invoice", text):
            assert field.low_confidence == (field.value is None)
            assert field.low_confidence == (field.confidence < CONFIDENCE_BAR)
            assert field.extractor_version == EXTRACTOR_VERSION
    for field in extract_fields("receipt", receipt(total="1.00")):
        assert field.low_confidence == (field.value is None)


def test_case15_malformed_total_line() -> None:
    got = extract_fields("invoice", invoice(total="1234,50"))
    assert _low_names(got) == {"total_minor"}
    _unchanged(extract_fields("invoice", invoice()), got, {"total_minor"})


def test_case16_foreign_label() -> None:
    got = extract_fields("invoice", invoice(supplier_label="Vendor"))
    assert _low_names(got) == {"supplier"}
    _unchanged(extract_fields("invoice", invoice()), got, {"supplier"})


def test_case17_well_formed_wrong_value_is_not_low() -> None:
    gold_name = "Acme Corp"
    got = by_name(extract_fields("invoice", invoice(supplier="Zephrane Holdings")))
    assert got["supplier"].value != gold_name
    assert got["supplier"].value == "Zephrane Holdings"
    assert got["supplier"].confidence == 0.99
    assert not got["supplier"].low_confidence


def test_case18_trailing_space_and_crlf() -> None:
    text = invoice().replace("Total: 125.50 EUR\n", "Total: 125.50 EUR \n")
    got = extract_fields("invoice", text)
    assert "total_minor" in _low_names(got)
    assert by_name(got)["total_minor"].value is None
    lf = extract_fields("invoice", invoice())
    assert extract_fields("invoice", invoice(crlf=True)) == lf


# --- review findings (slice 2 review, 2026-12-25) -------------------------------------------


def test_review_cr002_non_ascii_digits_are_not_a_date() -> None:
    """A date in another script's digits would be stored as good and never fall in a period."""
    for bad in ("٢٠٢٤-٠٧-١٥", "２０２４-０７-１５"):
        fields = {f.name: f for f in extract_fields("invoice", invoice(issue=bad))}
        assert fields["issue_date"].low_confidence, bad
        assert fields["issue_date"].value is None, bad


def test_review_si001_extractor_fault_is_logged_not_silent(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    from document_assistant.ingest import extract as module
    from structlog.testing import capture_logs

    def boom(doc_type: str, text: str) -> list[FieldValue]:
        raise RuntimeError("secret text must not be logged")

    monkeypatch.setattr(module, "_extract", boom)
    with capture_logs() as logs:
        fields = extract_fields("invoice", invoice())
    assert fields and all(f.low_confidence and f.value is None for f in fields)
    assert [(e["event"], e["doc_type"], e["error"]) for e in logs] == [
        ("ingest.extract.failed", "invoice", "RuntimeError")
    ]
    assert "secret" not in repr(logs)
