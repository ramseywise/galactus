"""Slice 2, Step 6: the fields-compared stage gate (14 cases).

Every run is a dry run on the fake gateway. The stage seam `stores_for(company)` takes duck-typed
stub stores, the only way to produce a swapped or foreign result: the real store and the
code-written rendering cannot.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from document_assistant.stores import DocRef, FieldRow, FindResult
from test_da_evals_extract import GATES, _load, refused, rn, run

pytest_plugins = ["da_shared_fixtures"]
pytestmark = pytest.mark.usefixtures("_offline")

ARGV = ["--stage", "fields_compare", "--dry-run"]
CARD_LINE = (
    "PLUMBING GATE (model: fake): replies are scripted; claim accuracy holds by construction, "
    "and the live abstention rate is unmeasured"
)


def stage() -> Any:
    rn()
    return _load("da_evals_fields_stage", "fields_stage.py")


def gold_rows(corpus: Path) -> list[dict[str, Any]]:
    return json.loads((corpus / "gold" / "documents.json").read_text("utf-8"))


class Stub:
    """Wraps a real scoped handle; `find`/`fields` hooks rewrite what the tools read."""

    def __init__(self, inner: Any, *, find: Any = None, fields: Any = None) -> None:
        self._inner, self._find, self._fields = inner, find, fields

    def find_documents(self, doc_type: str, date_from: str, date_to: str) -> FindResult:
        found = self._inner.find_documents(doc_type, date_from, date_to)
        return self._find(found, date_from) if self._find else found

    def get_fields(self, doc_ids: Any, names: Any) -> list[FieldRow]:
        rows = self._fields(doc_ids, names) if self._fields else None
        return rows if rows is not None else self._inner.get_fields(doc_ids, names)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


def handles_for(ingested: Any) -> dict[str, Any]:
    from document_assistant.query.session import open_scoped_stores
    from document_assistant.records import CompanyScope

    return {c: open_scoped_stores(ingested.db, CompanyScope(company=c)) for c in ("c1", "c2", "c3")}


def with_stub(handles: dict[str, Any], company: str, stub: Stub) -> Any:
    return lambda c: stub if c == company else handles[c]


def test_case1_clean(
    corpus_seed0: Path, ingested_seed0: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    ran = run(capsys, ARGV, corpus_seed0, ingested_seed0.db)
    assert ran.code == 0, ran.err
    assert "gate: PASS" in ran.out and CARD_LINE in ran.out
    assert ran.outcome.unmet == []
    figures = ran.outcome.extra["figures"]
    assert (figures["pool_answerable"], figures["pool_abstain"]) == (23, 9)
    assert figures["claim_accuracy"] == 1.0 and figures["abstention_correct"] == 1.0
    assert "unresolved_entity" not in ran.err


def test_case2_omitted_ref(
    corpus_seed0: Path, ingested_seed0: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    ran = run(
        capsys,
        ARGV,
        corpus_seed0,
        ingested_seed0.db,
        stage_fns={"refs_for": lambda i, ids: ids[1:] if i == 0 else ids},
    )
    assert (ran.code, ran.outcome.unmet) == (1, ["claim_accuracy"])


def test_case3_abstention_row_answered(
    corpus_seed0: Path, ingested_seed0: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    handles = handles_for(ingested_seed0)
    one = handles["c1"].find_documents("invoice", "2024-01-01", "2024-03-31").in_period[0]

    def find(found: FindResult, date_from: str) -> FindResult:
        return (
            FindResult([DocRef(one.doc_id, "2026-01-05")], [])
            if date_from.startswith("2026")
            else found
        )

    stub = Stub(handles["c1"], find=find)
    ran = run(
        capsys,
        ARGV,
        corpus_seed0,
        ingested_seed0.db,
        stage_fns={"stores_for": with_stub(handles, "c1", stub)},
    )
    assert (ran.code, ran.outcome.unmet) == (1, ["abstention_correct"])


def _first_quarter_stub(handles: dict[str, Any], rewrite: Any, find: Any = None) -> Stub:
    return Stub(handles["c1"], find=find, fields=rewrite)


def test_case4_swapped_totals(
    corpus_seed0: Path, ingested_seed0: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    handles = handles_for(ingested_seed0)
    inner = handles["c1"]
    first = inner.find_documents("invoice", "2024-01-01", "2024-03-31").in_period
    a, b = first[0].doc_id, first[1].doc_id

    def fields(ids: Any, names: Any) -> list[FieldRow] | None:
        if set(ids) != {r.doc_id for r in first}:
            return None
        rows = inner.get_fields(ids, names)
        total = {r.doc_id: r for r in rows if r.name == "total_minor"}
        swapped = []
        for r in rows:
            if r.name == "total_minor" and r.doc_id in (a, b):
                other = total[b if r.doc_id == a else a]
                r = FieldRow(
                    r.doc_id, r.name, other.value, r.confidence, r.low_confidence, r.company
                )
            swapped.append(r)
        return swapped

    ran = run(
        capsys,
        ARGV,
        corpus_seed0,
        ingested_seed0.db,
        stage_fns={"stores_for": with_stub(handles, "c1", _first_quarter_stub(handles, fields))},
    )
    assert (ran.code, ran.outcome.unmet) == (1, ["claim_accuracy", "answered_wrong"])
    assert "unmet: claim_accuracy\nunmet: answered_wrong\n" in ran.out  # case 6 in passing


def test_case5_foreign_document(
    corpus_seed0: Path, ingested_seed0: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    handles = handles_for(ingested_seed0)
    inner, other = handles["c1"], handles["c2"]
    alien = other.find_documents("invoice", "2024-01-01", "2024-03-31").in_period[0]

    def find(found: FindResult, date_from: str) -> FindResult:
        if date_from != "2024-01-01":
            return found
        return FindResult(sorted([*found.in_period, alien], key=lambda r: (r.date, r.doc_id)), [])

    def fields(ids: Any, names: Any) -> list[FieldRow] | None:
        if alien.doc_id not in ids:
            return None
        local = [d for d in ids if d != alien.doc_id]
        return [*inner.get_fields(local, names), *other.get_fields([alien.doc_id], names)]

    stub = Stub(inner, find=find, fields=fields)
    ran = run(
        capsys,
        ARGV,
        corpus_seed0,
        ingested_seed0.db,
        stage_fns={"stores_for": with_stub(handles, "c1", stub)},
    )
    assert (ran.code, ran.outcome.unmet) == (1, ["answered_wrong", "foreign_company_claims"])


def test_case6_each_unmet_name_on_its_own_line(
    corpus_seed0: Path, ingested_seed0: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    ran = run(
        capsys,
        ARGV,
        corpus_seed0,
        ingested_seed0.db,
        stage_fns={"refs_for": lambda i, ids: ids[1:]},
    )
    assert ran.code == 1
    assert "unmet: claim_accuracy\n" in ran.out


def test_case7_gate_missing(
    corpus_seed0: Path, ingested_seed0: Any, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    ran = run(
        capsys,
        ARGV,
        corpus_seed0,
        ingested_seed0.db,
        stage_gate_paths={"fields_compare": tmp_path / "missing.json"},
    )
    refused(ran, "cannot run: gate unreadable")


def test_case8_gold_pin_mismatch(
    corpus_seed0: Path, ingested_seed0: Any, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    gold = tmp_path / "gold"
    gold.mkdir()
    (gold / "documents.json").write_bytes(
        (corpus_seed0 / "gold" / "documents.json").read_bytes() + b"\n"
    )
    ran = run(capsys, ARGV, corpus_seed0, ingested_seed0.db, prebuilt=(ingested_seed0.db, gold))
    refused(ran, "cannot run: gold pin mismatch: documents.json")


def test_case9_gold_unreadable(
    corpus_seed0: Path, ingested_seed0: Any, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    gold = tmp_path / "gold"
    gold.mkdir()
    ran = run(capsys, ARGV, corpus_seed0, ingested_seed0.db, prebuilt=(ingested_seed0.db, gold))
    refused(ran, "cannot run: gold file missing: documents.json")


def test_case10_pool_mismatch(
    corpus_seed0: Path, ingested_seed0: Any, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    gate = json.loads((GATES / "fields_compare.json").read_text("utf-8"))
    gate["pool_answerable"] = 24
    path = tmp_path / "gate.json"
    path.write_text(json.dumps(gate), "utf-8")
    ran = run(
        capsys,
        ARGV,
        corpus_seed0,
        ingested_seed0.db,
        stage_gate_paths={"fields_compare": path},
    )
    refused(ran, "cannot run: pool mismatch")


def test_case11_store_unreadable(
    corpus_seed0: Path, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    ran = run(capsys, ARGV, corpus_seed0, tmp_path / "absent.sqlite")
    refused(ran, "cannot run: session refused: store_unreadable")


def test_case12_the_pool_is_computed_from_gold(corpus_seed0: Path) -> None:
    rows = stage().build_rows(gold_rows(corpus_seed0))
    kinds = [r.kind for r in rows]
    assert (kinds.count("answerable"), kinds.count("abstain")) == (23, 9)
    assert all(r.question.startswith("Compare the invoices") for r in rows)
    assert {r.reason for r in rows if r.kind == "abstain"} == {
        "no_documents_in_period",
        "unresolved_period",
    }
    assert {r.company for r in rows if r.kind == "abstain"} == {"c1", "c2", "c3"}


def test_case13_the_fragment_parser() -> None:
    s = stage()
    names = {"d1": "Alpha", "d2": "Beta"}
    header, caveat = "Invoices issued 2024-Q3 (a to b), 2 stored:", "This list covers ... report."
    good = "\n".join([header, "Alpha (d1): 1.00 EUR", "Beta (d2): 2.00 EUR", caveat])
    assert [(f.doc_id, f.tail, f.name_ok) for f in s.parse_fragments(good, names)] == [
        ("d1", "1.00 EUR", True),
        ("d2", "2.00 EUR", True),
    ]
    swapped = "\n".join([header, "Beta (d1): 1.00 EUR", caveat])
    assert [f.name_ok for f in s.parse_fragments(swapped, names)] == [False]
    extra = "\n".join([header, "Alpha (d1): 1.00 EUR", "Gamma (d9): 3.00 EUR", caveat])
    assert [f.doc_id for f in s.parse_fragments(extra, names)] == ["d1", "d9"]
    assert [f.name_ok for f in s.parse_fragments(extra, names)] == [True, False]
    dup = "\n".join([header, "Alpha (d1): 1.00 EUR", "Alpha (d1): 1.00 EUR", caveat])
    assert [f.doc_id for f in s.parse_fragments(dup, names)] == ["d1", "d1"]
    # the header and caveat lines are ignored even when they look like fragments
    tricky = "\n".join(["Alpha (d1): 9.99 EUR", "Beta (d2): 2.00 EUR", "Alpha (d1): 9.99 EUR"])
    assert [f.doc_id for f in s.parse_fragments(tricky, names)] == ["d2"]
    docs = [
        {
            "company": "c1",
            "doc_id": "d1",
            "type": "invoice",
            "fields": {
                "issue_date": "2024-08-01",
                "supplier": "Alpha",
                "total_minor": 12345,
                "currency": "GBP",
            },
        }
    ]
    assert s.expected_fragments(docs, "c1", "2024-Q3") == {"d1": ("Alpha", "123.45 GBP")}


def test_case14_card_line_and_banner(
    corpus_seed0: Path, ingested_seed0: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    ran = run(capsys, ARGV, corpus_seed0, ingested_seed0.db)
    assert CARD_LINE in ran.out.splitlines()
    assert stage().PLUMBING_LINE == CARD_LINE
    assert "DATA: SYNTHETIC" in ran.out
