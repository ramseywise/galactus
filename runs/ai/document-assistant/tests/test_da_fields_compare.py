"""Slice 2, Step 5: the fields-compared shape end to end (76 numbered cases, 98 collected).

Every run uses the fake gateway; planted stores are copies of the ingested seed-0 store under
pytest's tmp_path, so nothing outside it is written. A script is the exact list of replies the
fake returns (patterns A to E of the plan): `[find, get, good]` is three model calls and three
tool calls (the find, the code-driven name read, the model's get).
"""

from __future__ import annotations

import inspect
import json
import re
import shutil
import sqlite3
import unicodedata
from pathlib import Path
from typing import Any

import pytest
from document_assistant import tools
from document_assistant.config import Config, load_config
from document_assistant.gateway import FakeGateway
from document_assistant.ingest import pipeline
from document_assistant.query import graph as graph_module
from document_assistant.query import output_checks
from document_assistant.query.graph import (
    FIELDS_SYSTEM,
    NODE_NAMES,
    PROMPT_VERSION,
    UnsourcedAnswer,
    release_answer,
    run_query,
)
from document_assistant.query.input_checks import detect_shape, parse_period, read_caps
from document_assistant.query.output_checks import NUMBER_WORDS, format_minor
from document_assistant.query.session import SessionRefused, open_scoped_stores
from document_assistant.query.state import QueryResult, QueryState, Source
from document_assistant.records import CompanyScope, GatewayResponse, ToolCall
from structlog.testing import capture_logs

pytest_plugins = ["da_shared_fixtures"]
pytestmark = pytest.mark.usefixtures("_offline")

CAVEAT = (
    "This list covers stored documents only; files that could not be read at ingest are not "
    "included and are listed in the ingest report."
)
NAME_FIELD = {"invoice": "supplier", "receipt": "merchant"}
DATE_FIELD = {"invoice": "issue_date", "receipt": "date"}
Q3 = "Compare invoices for 2024-Q3"
BOUNDS = {
    1: ("01-01", "03-31"),
    2: ("04-01", "06-30"),
    3: ("07-01", "09-30"),
    4: ("10-01", "12-31"),
}


# --- scripting helpers -------------------------------------------------------------------------


def call(name: str, **arguments: Any) -> GatewayResponse:
    return GatewayResponse(text="", tool_call=ToolCall(name=name, arguments=arguments), tokens=10)


def find(doc_type: str = "invoice") -> GatewayResponse:
    return call("find_documents", doc_type=doc_type)


def get(ids: list[str], names: list[str] | None = None, kind: str = "invoice") -> GatewayResponse:
    wanted = names if names is not None else [NAME_FIELD[kind], "total_minor", "currency"]
    return call("get_fields", doc_ids=list(ids), names=wanted)


def refs(ids: list[str]) -> GatewayResponse:
    return GatewayResponse(text=json.dumps({"refs": list(ids)}), tokens=10)


def raw(text: str) -> GatewayResponse:
    return GatewayResponse(text=text, tokens=10)


def pattern_a(ids: list[str], kind: str = "invoice") -> list[GatewayResponse]:
    return [find(kind), get(ids, kind=kind), refs(ids)]


def pattern_b(ids: list[str], bad: GatewayResponse, kind: str = "invoice") -> list[Any]:
    return [find(kind), get(ids, kind=kind), bad, bad]


def ask(
    db: Path,
    company: str,
    question: str,
    script: list[GatewayResponse],
    config: Config | None = None,
) -> tuple[QueryResult, FakeGateway]:
    gateway = FakeGateway(script)
    handle = open_scoped_stores(db, CompanyScope(company=company))
    result = run_query(question, config or load_config(), gateway, handle)
    return result, gateway


def counts(result: QueryResult) -> tuple[int, int]:
    return result.model_calls, result.tool_calls


# --- the store and gold ------------------------------------------------------------------------


def quarter_of(date: str) -> str:
    return f"{date[:4]}-Q{(int(date[5:7]) - 1) // 3 + 1}"


@pytest.fixture(scope="session")
def gold(corpus_seed0: Path) -> list[dict[str, Any]]:
    return json.loads((corpus_seed0 / "gold" / "documents.json").read_text("utf-8"))


@pytest.fixture
def db(ingested_seed0: Any) -> Path:
    return ingested_seed0.db


def docs(gold: list[dict[str, Any]], company: str, kind: str, quarter: str) -> list[dict[str, Any]]:
    rows = [
        r
        for r in gold
        if r["company"] == company
        and r["type"] == kind
        and quarter_of(r["fields"][DATE_FIELD[kind]]) == quarter
    ]
    return sorted(rows, key=lambda r: r["doc_id"])


def ids_of(rows: list[dict[str, Any]]) -> list[str]:
    return [r["doc_id"] for r in rows]


def name_of(row: dict[str, Any]) -> str:
    return str(row["fields"][NAME_FIELD[row["type"]]])


def fragment(row: dict[str, Any]) -> str:
    f = row["fields"]
    return f"{name_of(row)} ({row['doc_id']}): {format_minor(f['total_minor'])} {f['currency']}"


def lines_of(result: QueryResult) -> list[str]:
    assert result.answer is not None
    return result.answer.split("\n")


class Plant:
    """A writable copy of the ingested store."""

    def __init__(self, src: Path, tmp_path: Path, name: str = "planted.sqlite") -> None:
        tmp_path.mkdir(parents=True, exist_ok=True)
        self.path = tmp_path / name
        shutil.copyfile(src, self.path)
        self.con = sqlite3.connect(self.path)

    def field(
        self,
        company: str,
        doc_id: str,
        name: str,
        value: str | None,
        *,
        low: bool = False,
        absent: bool = False,
    ) -> None:
        self.con.execute(
            "DELETE FROM fields WHERE company=? AND doc_id=? AND name=?", (company, doc_id, name)
        )
        if absent:
            return
        self.con.execute(
            "INSERT INTO fields (company, doc_id, name, value, raw, confidence, low_confidence,"
            " extractor_version) VALUES (?,?,?,?,?,?,?,?)",
            (
                company,
                doc_id,
                name,
                None if low else value,
                value,
                0.3 if low else 0.99,
                int(low),
                "rules-1",
            ),
        )

    def doc(
        self,
        company: str,
        doc_id: str,
        kind: str,
        *,
        name: str | None,
        date: str | None,
        total: str | None = "10000",
        currency: str | None = "EUR",
        name_low: bool = False,
        date_low: bool = False,
    ) -> str:
        self.con.execute(
            "INSERT INTO documents (company, doc_id, type, path, raw_text, counterparty,"
            " unclassified_reason) VALUES (?,?,?,?,?,NULL,NULL)",
            (company, doc_id, kind, f"{company}/{kind}/{doc_id}.txt", "x"),
        )
        self.field(company, doc_id, NAME_FIELD[kind], name, low=name_low, absent=name is None)
        self.field(
            company,
            doc_id,
            DATE_FIELD[kind],
            date,
            low=date_low,
            absent=date is None and not date_low,
        )
        self.field(company, doc_id, "total_minor", total, absent=total is None)
        self.field(company, doc_id, "currency", currency, absent=currency is None)
        return doc_id

    def done(self) -> Path:
        self.con.commit()
        self.con.close()
        return self.path


def plant(db: Path, tmp_path: Path) -> Plant:
    return Plant(db, tmp_path)


def good_for(
    db: Path,
    company: str,
    question: str,
    ids: list[str],
    kind: str = "invoice",
) -> tuple[QueryResult, FakeGateway]:
    return ask(db, company, question, pattern_a(ids, kind))


# --- routing and period (cases 1 to 14) --------------------------------------------------------


@pytest.mark.parametrize(
    "question",
    [
        "compare invoices for 2024-Q3",
        "compare invoices for 2024-q3",
        "compare invoices for Q3 2024",
        "List the invoices for 2024-Q3 and their totals",
        "What did we invoice in 2024-Q3?",
    ],
    ids=["case1", "case2", "case3", "case4", "case5"],
)
def test_case1_to_5_route_to_fields(question: str) -> None:
    assert detect_shape(question) == "fields"


def test_case6_french_without_a_year_abstains(db: Path) -> None:
    question = "Comparez les factures du 3e trimestre"
    assert detect_shape(question) == "fields"
    result, gw = ask(db, "c1", question, [])
    assert (result.outcome, result.reason, result.model_calls) == (
        "abstained",
        "unresolved_period",
        0,
    )
    assert result.answer is None
    assert gw.calls == []


def test_case7_french_period_tokens() -> None:
    for token in ("2024-T3", "T3 2024", "3e trimestre 2024"):
        period = parse_period(f"Comparez les factures {token}")
        assert period is not None, token
        assert (period.start, period.end) == ("2024-07-01", "2024-09-30")


def test_case8_this_quarter_has_no_period(db: Path) -> None:
    question = "compare the invoices this quarter"
    assert detect_shape(question) == "fields"
    result, gw = ask(db, "c1", question, [])
    assert (result.reason, counts(result)) == ("unresolved_period", (0, 0))
    assert gw.calls == []


def test_case9_no_gold_or_hard_question_is_rerouted(corpus_seed0: Path) -> None:
    gold_dir = corpus_seed0 / "gold"
    gold_questions = [q["question"] for q in json.loads((gold_dir / "questions.json").read_text())]
    hard = json.loads((gold_dir / "questions_hard.json").read_text())
    hard_questions = [
        x["question"]
        for v in hard.values()
        if isinstance(v, list)
        for x in v
        if isinstance(x, dict) and "question" in x
    ]
    assert (len(gold_questions), len(hard_questions)) == (120, 300)
    assert [q for q in gold_questions + hard_questions if detect_shape(q) == "fields"] == []


def test_case10_clause_guard_abstains(
    tmp_path: Path, db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(graph_module, "detect_shape", lambda _q: "clause")
    result, gw = ask(db, "c1", "Compare invoices for 2024-Q3", [])
    assert (result.outcome, result.reason) == ("abstained", "unresolved_period")
    assert result.source == [] and result.answer is None
    assert gw.calls == []


def test_case11_parse_period_bounds() -> None:
    for quarter, (start, end) in BOUNDS.items():
        p = parse_period(f"invoices 2024-Q{quarter}")
        assert p is not None and (p.start, p.end) == (f"2024-{start}", f"2024-{end}")
        assert p.label == f"2024-Q{quarter}"


def test_case12_list_all_invoices(db: Path) -> None:
    assert detect_shape("List all invoices") == "fields"
    result, gw = ask(db, "c1", "List all invoices", [])
    assert (result.reason, result.model_calls) == ("unresolved_period", 0)
    assert gw.calls == []


def test_case13_two_periods(db: Path) -> None:
    result, _ = ask(db, "c1", "Compare invoices for 2024-Q3 and 2024-Q4", [])
    assert (result.reason, counts(result)) == ("unresolved_period", (0, 0))
    assert result.detail == "ambiguous"


def test_case14_same_period_twice() -> None:
    p = parse_period("Compare invoices for 2024-Q3 and Q3 2024")
    assert p is not None and p.label == "2024-Q3"


# --- payment, amount, billing and cost routing (cases 15 to 22) ---------------------------------


def _abstains_period(db: Path, question: str) -> None:
    assert detect_shape(question) == "fields"
    result, gw = ask(db, "c1", question, [])
    assert (result.outcome, result.reason) == ("abstained", "unresolved_period")
    assert counts(result) == (0, 0)
    assert result.source == [] and result.answer is None
    assert gw.calls == []


def test_case15_how_much_in_march(db: Path) -> None:
    _abstains_period(db, "How much did we pay Acme in March?")


def test_case16_pay_in_a_year(db: Path) -> None:
    _abstains_period(db, "What did we pay in 2024?")


def test_case17_french_payment(db: Path) -> None:
    _abstains_period(db, "Combien avons-nous payé à Acme en mars ?")


def test_case18_payment_terms_stay_clause() -> None:
    assert (
        detect_shape("What does the contract with Pomerelle Dask SAS say about payment terms?")
        == "clause"
    )
    question = (
        "Que prévoit le contrat avec Pomerelle Dask SAS au sujet de les conditions de paiement ?"
    )
    assert detect_shape(question) == "clause"


def test_case19_bill_in_a_year(db: Path) -> None:
    _abstains_period(db, "What did Acme bill us in 2024?")


def test_case20_french_facture_in_a_year(db: Path) -> None:
    _abstains_period(db, "Combien Acme nous a-t-il facturé en 2024 ?")


@pytest.mark.parametrize(
    "question",
    [
        "What did we bill in total",
        "What was billed to Acme",
        "What was invoiced",
        "Which charges did Acme add",
        "What costs did Acme add",
        "Qu'avons-nous facturé à Acme",
        "Quel coût pour Acme",
        "Quels frais Acme a-t-il ajoutés",
        "Total in 2024.",
    ],
)
def test_case21_trigger_list(db: Path, question: str) -> None:
    _abstains_period(db, question)


def test_case22_iso_dates_stay_clause() -> None:
    for question in (
        "What is the governing law as of 2024-12-02?",
        "Quelle loi s'applique au 2025-09-29 ?",
    ):
        assert detect_shape(question) == "clause", question


# --- document type (cases 23 to 28) -------------------------------------------------------------


def test_case23_receipts_use_the_date_field(db: Path, gold: list[dict[str, Any]]) -> None:
    rows = docs(gold, "c1", "receipt", "2025-Q3")
    assert len(rows) == 8
    question = "Compare receipts for 2025-Q3"
    result, _ = good_for(db, "c1", question, ids_of(rows), "receipt")
    assert (result.outcome, counts(result)) == ("answered", (3, 3))
    assert lines_of(result)[0].startswith("Receipts dated 2025-Q3")
    for r in rows:
        assert fragment(r) in lines_of(result)
    inv = docs(gold, "c1", "invoice", "2025-Q3")
    result, _ = good_for(db, "c1", "Compare invoices for 2025-Q3", ids_of(inv))
    assert lines_of(result)[0].startswith("Invoices issued 2025-Q3")


def test_case24_both_nouns(db: Path) -> None:
    result, gw = ask(db, "c1", "Compare invoices and receipts for 2024-Q3", [])
    assert (result.reason, counts(result)) == ("ambiguous_doc_type", (0, 0))
    assert "invoices" in result.detail and "receipts" in result.detail
    assert gw.calls == []


def test_case25_no_noun(db: Path) -> None:
    result, gw = ask(db, "c1", "What did we pay in 2024-Q3?", [])
    assert (result.reason, counts(result)) == ("unresolved_doc_type", (0, 0))
    assert gw.calls == []


def test_case26_wrong_doc_type_then_recovery(db: Path, gold: list[dict[str, Any]]) -> None:
    ids = ids_of(docs(gold, "c1", "invoice", "2024-Q3"))
    script = [find("receipt"), find("invoice"), get(ids), refs(ids)]
    result, gw = ask(db, "c1", Q3, script)
    assert (result.outcome, counts(result)) == ("answered", (4, 4))
    second = gw.calls[1]["messages"][-1]["content"]
    assert second == "find_documents error: doc_type"
    res = tools.run_tool(
        "find_documents",
        {"doc_type": "receipt"},
        open_scoped_stores(db, CompanyScope(company="c1")),
        counterparty=None,
        period=parse_period(Q3),
        doc_type="invoice",
    )
    assert (res.status, res.detail, res.documents) == ("error", tools.DETAIL_DOC_TYPE, [])


def test_case27_second_find_is_an_error(db: Path, gold: list[dict[str, Any]]) -> None:
    ids = ids_of(docs(gold, "c1", "invoice", "2024-Q3"))
    extra = ids_of(docs(gold, "c1", "invoice", "2024-Q4"))[0]
    bad = refs([*ids, extra])
    result, gw = ask(db, "c1", Q3, [find(), find(), get(ids), bad, bad])
    assert (result.outcome, result.reason) == ("abstained", "unknown_ref")
    assert counts(result) == (5, 4)
    assert gw.calls[2]["messages"][-1]["content"] == "find_documents error: repeat"


def test_case28_receipt_name_field_follows_the_type(db: Path, gold: list[dict[str, Any]]) -> None:
    ids = ids_of(docs(gold, "c1", "receipt", "2025-Q3"))
    script = pattern_b(ids, refs(ids), "receipt")
    script[1] = get(ids, ["supplier", "total_minor", "currency"])
    result, _ = ask(db, "c1", "Compare receipts for 2025-Q3", script)
    assert (result.outcome, result.reason) == ("abstained", "fields_incomplete")
    assert counts(result) == (4, 3)


# --- stops after find_documents (cases 29 to 32) -----------------------------------------------


def test_case29_no_documents_in_period(db: Path) -> None:
    result, _ = ask(db, "c1", "Compare invoices for 2026-Q1", [find()])
    assert (result.outcome, result.reason) == ("abstained", "no_documents_in_period")
    assert result.answer is None and counts(result) == (1, 1)


def test_case30_unplaced_document(db: Path, tmp_path: Path) -> None:
    p = plant(db, tmp_path)
    p.doc("c1", "c1-invoice-901", "invoice", name="Ghost SAS", date="2024-08-01", date_low=True)
    result, _ = ask(p.done(), "c1", Q3, [find()])
    assert (result.outcome, result.reason) == ("abstained", "unplaced_documents")
    assert "c1-invoice-901" in result.detail
    assert counts(result) == (1, 1)


def test_case31_unplaced_is_global_for_the_company(
    db: Path, tmp_path: Path, gold: list[dict[str, Any]]
) -> None:
    p = plant(db, tmp_path)
    p.doc("c1", "c1-invoice-901", "invoice", name="Ghost SAS", date="2024-08-01", date_low=True)
    path = p.done()
    result, _ = ask(path, "c1", "Compare invoices for 2024-Q1", [find()])
    assert (result.reason, counts(result)) == ("unplaced_documents", (1, 1))
    assert "c1-invoice-901" in result.detail
    ids = ids_of(docs(gold, "c2", "invoice", "2024-Q1"))
    result, _ = good_for(path, "c2", "Compare invoices for 2024-Q1", ids)
    assert result.outcome == "answered"


def test_case32_too_many_documents(db: Path, tmp_path: Path) -> None:
    p = plant(db, tmp_path)
    for n in range(3):
        p.doc("c1", f"c1-invoice-90{n}", "invoice", name=f"Extra {n} SAS", date="2024-08-01")
    result, _ = ask(p.done(), "c1", Q3, [find()])
    assert (result.outcome, result.reason) == ("abstained", "too_many_documents")
    assert "11" in result.detail and "10" in result.detail
    assert counts(result) == (1, 1)


# --- the supplier term (cases 33 to 46) --------------------------------------------------------


def _supplier_with_two(gold: list[dict[str, Any]]) -> tuple[str, list[str]]:
    rows = docs(gold, "c1", "invoice", "2024-Q3")
    names = [name_of(r) for r in rows]
    name = next(n for n in names if names.count(n) == 2)
    return name, [r["doc_id"] for r in rows if name_of(r) == name]


def test_case33_one_named_supplier(db: Path, gold: list[dict[str, Any]]) -> None:
    name, ids = _supplier_with_two(gold)
    result, gw = good_for(db, "c1", f"Compare invoices from {name} for 2024-Q3", ids)
    assert (result.outcome, counts(result)) == ("answered", (3, 3))
    text = lines_of(result)
    assert text[0] == (
        f"Invoices from {name} issued 2024-Q3 (2024-07-01 to 2024-09-30), {len(ids)} stored:"
    )
    assert len(text) == len(ids) + 2
    assert gw.calls[1]["messages"][-1]["content"] == "to mention: " + ", ".join(ids)


def test_case34_unknown_supplier(db: Path) -> None:
    result, _ = ask(db, "c1", "Compare invoices from Nonexistent Holdings for 2024-Q3", [find()])
    assert (result.outcome, result.reason) == ("abstained", "unresolved_entity")
    assert "nonexistent" in result.detail.casefold()
    assert result.answer is None and counts(result) == (1, 2)


def test_case35_nested_names(db: Path, tmp_path: Path) -> None:
    p = plant(db, tmp_path)
    p.doc("c1", "c1-invoice-901", "invoice", name="Acme", date="2024-08-01")
    p.doc("c1", "c1-invoice-902", "invoice", name="Acme Corp", date="2024-08-02")
    path = p.done()
    result, _ = ask(path, "c1", "Compare invoices from Acme Corp for 2024-Q3", [find()])
    assert (result.reason, counts(result)) == ("ambiguous_entity", (1, 2))
    result, _ = good_for(path, "c1", "Compare invoices from Acme for 2024-Q3", ["c1-invoice-901"])
    assert result.outcome == "answered"
    assert lines_of(result)[0].startswith("Invoices from Acme issued 2024-Q3")


def test_case36_all_is_not_a_supplier(db: Path, gold: list[dict[str, Any]]) -> None:
    ids = ids_of(docs(gold, "c1", "invoice", "2024-Q3"))
    for question in ("Compare all invoices for 2024-Q3", "Show me all invoices for 2024-Q3"):
        result, _ = good_for(db, "c1", question, ids)
        assert result.outcome == "answered", (question, result.reason, result.detail)


def test_case37_french_question_english_header(db: Path, gold: list[dict[str, Any]]) -> None:
    ids = ids_of(docs(gold, "c1", "invoice", "2024-Q3"))
    result, _ = good_for(db, "c1", "Montrez-moi toutes les factures du 2024-T3", ids)
    assert result.outcome == "answered", (result.reason, result.detail)
    assert lines_of(result)[0].startswith("Invoices issued 2024-Q3")


def _planted_unreadable(db: Path, tmp_path: Path, *, absent: bool) -> tuple[Path, str]:
    p = plant(db, tmp_path)
    doc = p.doc(
        "c1",
        "c1-invoice-901",
        "invoice",
        name="Hidden" if not absent else None,
        date="2024-08-01",
        name_low=not absent,
    )
    return p.done(), doc


def test_case38_unreadable_names_guard(
    db: Path, tmp_path: Path, gold: list[dict[str, Any]]
) -> None:
    rows = docs(gold, "c1", "invoice", "2024-Q3")
    question = f"Compare invoices from {name_of(rows[0])} for 2024-Q3"
    for absent in (False, True):
        path, planted = _planted_unreadable(
            db, tmp_path / ("absent" if absent else "low"), absent=absent
        )
        result, _ = ask(path, "c1", question, [find()])
        assert (result.outcome, result.reason) == ("abstained", "unresolved_entity")
        assert planted in result.detail and result.answer is None
    path, planted = _planted_unreadable(db, tmp_path / "answer", absent=False)
    ids = [*ids_of(rows), planted]
    result, _ = good_for(path, "c1", Q3, ids)
    assert result.outcome == "answered", (result.reason, result.detail)
    text = lines_of(result)
    assert text[0].endswith(f"{len(ids)} stored:")
    assert f"supplier not read with confidence ({planted}): 100.00 EUR" in text


def _total_logistik(db: Path, tmp_path: Path, name: str = "Total Logistik") -> tuple[Path, str]:
    p = plant(db, tmp_path)
    doc = p.doc("c1", "c1-invoice-901", "invoice", name=name, date="2024-08-01")
    return p.done(), doc


def test_case39_partial_multi_token_name(db: Path, tmp_path: Path) -> None:
    path, doc = _total_logistik(db, tmp_path)
    result, _ = ask(path, "c1", "Compare invoices from Logistik for 2024-Q3", [find()])
    assert (result.outcome, result.reason) == ("abstained", "unresolved_entity")
    assert doc in result.detail and counts(result) == (1, 2)


def test_case40_full_multi_token_name(db: Path, tmp_path: Path) -> None:
    path, doc = _total_logistik(db, tmp_path)
    result, _ = good_for(path, "c1", "Compare invoices from Total Logistik for 2024-Q3", [doc])
    assert result.outcome == "answered", (result.reason, result.detail)
    assert lines_of(result)[0].startswith("Invoices from Total Logistik issued")
    assert len(lines_of(result)) == 3


def test_case41_no_name_token_is_unfiltered(
    db: Path, tmp_path: Path, gold: list[dict[str, Any]]
) -> None:
    path, doc = _total_logistik(db, tmp_path)
    ids = [*ids_of(docs(gold, "c1", "invoice", "2024-Q3")), doc]
    result, _ = good_for(path, "c1", Q3, ids)
    assert result.outcome == "answered" and len(lines_of(result)) == len(ids) + 2


def test_case42_question_word_is_a_name_token(db: Path, tmp_path: Path) -> None:
    path, doc = _total_logistik(db, tmp_path)
    result, _ = ask(path, "c1", "Show Total invoices for 2024-Q3", [find()])
    assert (result.outcome, result.reason) == ("abstained", "unresolved_entity")
    assert doc in result.detail


@pytest.mark.parametrize(
    "question",
    [
        "Compare invoices from Total for 2024-Q3",
        "Show Total invoices for 2024-Q3",
        "Compare total invoices for 2024-Q3",
        "List the total of the invoices for 2024-Q3",
    ],
)
def test_case43_vocabulary_only_name(db: Path, tmp_path: Path, question: str) -> None:
    path, doc = _total_logistik(db, tmp_path, name="Total")
    result, _ = ask(path, "c1", question, [find()])
    assert (result.outcome, result.reason) == ("abstained", "unresolved_entity")
    assert doc in result.detail and counts(result) == (1, 2)


def test_case44_vocabulary_only_name_unfiltered(
    db: Path, tmp_path: Path, gold: list[dict[str, Any]]
) -> None:
    path, doc = _total_logistik(db, tmp_path, name="Total")
    ids = [*ids_of(docs(gold, "c1", "invoice", "2024-Q3")), doc]
    result, _ = good_for(path, "c1", Q3, ids)
    assert result.outcome == "answered" and result.tool_calls == 3


def test_case45_the_invoice_company(db: Path, tmp_path: Path) -> None:
    path, doc = _total_logistik(db, tmp_path, name="The Invoice Company")
    result, _ = ask(path, "c1", "Compare the invoices for 2024-Q3", [find()])
    assert (result.outcome, result.reason) == ("abstained", "unresolved_entity")
    assert doc in result.detail


def test_case46_name_token_detail_wins_over_the_guard(db: Path, tmp_path: Path) -> None:
    p = plant(db, tmp_path)
    p.doc("c1", "c1-invoice-901", "invoice", name="Total Logistik", date="2024-08-01")
    p.doc("c1", "c1-invoice-902", "invoice", name="Hidden", date="2024-08-02", name_low=True)
    result, _ = ask(p.done(), "c1", "Show Total invoices for 2024-Q3", [find()])
    assert result.reason == "unresolved_entity"
    assert result.detail.startswith("a word of the question is also a word of a stored")
    assert "no confident supplier name" not in result.detail


# --- answers and rendering (cases 47 to 52) ----------------------------------------------------


def test_case47_a_correct_reply_is_rendered_from_stored_rows(
    db: Path, gold: list[dict[str, Any]]
) -> None:
    rows = docs(gold, "c1", "invoice", "2024-Q3")
    assert len(rows) == 8
    result, _ = good_for(db, "c1", Q3, ids_of(rows))
    assert (result.outcome, counts(result)) == ("answered", (3, 3))
    text = lines_of(result)
    assert text[1:-1] == [fragment(r) for r in rows]
    assert len(result.fields_source) == 8
    assert result.source == [] and result.quote is None
    assert {s.company for s in result.fields_source} == {"c1"}
    assert all("total_minor" in s.field_names for s in result.fields_source)


def test_case48_header_and_caveat_are_code(db: Path, gold: list[dict[str, Any]]) -> None:
    rows = docs(gold, "c1", "invoice", "2024-Q3")
    result, _ = good_for(db, "c1", Q3, ids_of(rows))
    text = lines_of(result)
    assert text[0] == "Invoices issued 2024-Q3 (2024-07-01 to 2024-09-30), 8 stored:"
    assert text[-1] == CAVEAT
    assert CAVEAT == output_checks.CAVEAT
    assert all(line == text[0] or line == CAVEAT or line in map(fragment, rows) for line in text)


def test_case49_currency_not_trusted(db: Path, tmp_path: Path, gold: list[dict[str, Any]]) -> None:
    rows = docs(gold, "c1", "invoice", "2024-Q3")
    p = plant(db, tmp_path)
    p.field("c1", rows[0]["doc_id"], "currency", "EUR", low=True)
    p.field("c1", rows[1]["doc_id"], "currency", "USD")
    result, _ = good_for(p.done(), "c1", Q3, ids_of(rows))
    assert result.outcome == "answered", (result.reason, result.detail)
    text = lines_of(result)
    for r in rows[:2]:
        line = next(x for x in text if f"({r['doc_id']})" in x)
        assert line == f"{name_of(r)} ({r['doc_id']}): currency not read with confidence"
        assert "EUR" not in line and not re.search(r"\d+\.\d{2}", line)


def test_case50_total_low(db: Path, tmp_path: Path, gold: list[dict[str, Any]]) -> None:
    rows = docs(gold, "c1", "invoice", "2024-Q3")
    p = plant(db, tmp_path)
    p.field("c1", rows[0]["doc_id"], "total_minor", "1", low=True)
    result, _ = good_for(p.done(), "c1", Q3, ids_of(rows))
    assert result.outcome == "answered"
    line = next(x for x in lines_of(result) if f"({rows[0]['doc_id']})" in x)
    assert line == f"{name_of(rows[0])} ({rows[0]['doc_id']}): total not read with confidence"


def test_case51_order_and_no_swap(db: Path, tmp_path: Path, gold: list[dict[str, Any]]) -> None:
    rows = docs(gold, "c1", "invoice", "2024-Q3")
    ids = ids_of(rows)
    forward, _ = ask(db, "c1", Q3, [find(), get(ids), refs(ids)])
    backward, _ = ask(db, "c1", Q3, [find(), get(ids), refs(ids[::-1])])
    assert forward.answer == backward.answer
    p = plant(db, tmp_path)
    a = p.doc("c1", "c1-invoice-901", "invoice", name="Alpha Ltd", date="2024-12-01", total="200")
    b = p.doc("c1", "c1-invoice-902", "invoice", name="Beta Ltd", date="2024-12-02", total="100")
    path = p.done()
    q = "Compare invoices for 2024-Q4"
    base = ids_of(docs(gold, "c1", "invoice", "2024-Q4"))
    # Q4 holds 7 stored invoices; two planted make 9 (still within the ceiling).
    result, _ = ask(path, "c1", q, [find(), get([*base, a, b]), refs([b, a, *base])])
    assert result.outcome == "answered", (result.reason, result.detail)
    text = lines_of(result)
    assert f"Alpha Ltd ({a}): 2.00 EUR" in text and f"Beta Ltd ({b}): 1.00 EUR" in text
    assert text.index(f"Alpha Ltd ({a}): 2.00 EUR") < text.index(f"Beta Ltd ({b}): 1.00 EUR")


def test_case52_format_minor(db: Path, tmp_path: Path, gold: list[dict[str, Any]]) -> None:
    for minor, text in [(0, "0.00"), (5, "0.05"), (99, "0.99"), (100, "1.00"), (123456, "1234.56")]:
        assert format_minor(minor) == text
    for bad in (-1, True, "5"):
        with pytest.raises(ValueError):
            format_minor(bad)  # type: ignore[arg-type]
    rows = docs(gold, "c1", "invoice", "2024-Q3")
    p = plant(db, tmp_path)
    p.field("c1", rows[0]["doc_id"], "total_minor", "-5")
    result, _ = good_for(p.done(), "c1", Q3, ids_of(rows))
    line = next(x for x in lines_of(result) if f"({rows[0]['doc_id']})" in x)
    assert line.endswith("total not read with confidence")


# --- reply checks (cases 53 to 58) -------------------------------------------------------------


def _ids(gold: list[dict[str, Any]]) -> list[str]:
    return ids_of(docs(gold, "c1", "invoice", "2024-Q3"))


def _bad_replies(ids: list[str]) -> dict[str, str]:
    listed = json.dumps(ids)
    return {
        "prose": f'Here you go {{"refs": {listed}}}',
        "extra_key": f'{{"refs": {listed}, "note": "x"}}',
        "missing_key": "{}",
        "not_list": '{"refs": "a"}',
        "non_string": '{"refs": [1]}',
        "top_list": listed,
        "repeat": json.dumps({"refs": [*ids, ids[0]]}),
    }


@pytest.mark.parametrize(
    "kind", ["prose", "extra_key", "missing_key", "not_list", "non_string", "top_list", "repeat"]
)
def test_case53_bad_reply(db: Path, gold: list[dict[str, Any]], kind: str) -> None:
    ids = _ids(gold)
    result, _ = ask(db, "c1", Q3, pattern_b(ids, raw(_bad_replies(ids)[kind])))
    assert (result.outcome, result.reason, counts(result)) == ("abstained", "bad_reply", (4, 3))


def test_case54_no_refs(db: Path, gold: list[dict[str, Any]]) -> None:
    result, _ = ask(db, "c1", Q3, pattern_b(_ids(gold), refs([])))
    assert (result.reason, counts(result)) == ("no_refs", (4, 3))


@pytest.mark.parametrize("which", ["other_company", "unretrieved"])
def test_case55_unknown_ref(db: Path, gold: list[dict[str, Any]], which: str) -> None:
    ids = _ids(gold)
    stranger = (
        ids_of(docs(gold, "c2", "invoice", "2024-Q3"))[0]
        if which == "other_company"
        else "c1-invoice-999"
    )
    result, _ = ask(db, "c1", Q3, pattern_b(ids, refs([*ids, stranger])))
    assert (result.outcome, result.reason, counts(result)) == ("abstained", "unknown_ref", (4, 3))
    assert stranger in result.detail


def test_case56_missing_documents(db: Path, gold: list[dict[str, Any]]) -> None:
    ids = _ids(gold)
    result, _ = ask(db, "c1", Q3, pattern_b(ids, refs(ids[1:])))
    assert (result.reason, counts(result)) == ("missing_documents", (4, 3))
    assert ids[0] in result.detail


@pytest.mark.parametrize("attempt", ["ranking", "range_dash", "range_du_au", "wrong_noun"])
def test_case57_prose_has_no_field_to_live_in(
    db: Path, gold: list[dict[str, Any]], attempt: str
) -> None:
    ids = _ids(gold)
    prose = {
        "ranking": "1. the largest invoice",
        "range_dash": "2024-07-01 - 2024-09-30",
        "range_du_au": "du 2024-07-01 au 2024-09-30",
        "wrong_noun": "Receipts issued 2024-Q3",
    }[attempt]
    bad = raw(json.dumps({"refs": ids, "answer": prose}))
    result, _ = ask(db, "c1", Q3, pattern_b(ids, bad))
    assert (result.outcome, result.reason) == ("abstained", "bad_reply")
    assert result.answer is None


def test_case58_number_words_pin() -> None:
    assert {"sept", "one", "percent", "half", "deux", "cent", "douze"} <= NUMBER_WORDS
    assert "NUMBER_WORDS" not in inspect.getsource(output_checks.check_fields_output)


# --- tools and graph (cases 59 to 76) ----------------------------------------------------------


def test_case59_eleven_ids(db: Path, gold: list[dict[str, Any]]) -> None:
    eleven = [f"c1-invoice-{n:03d}" for n in range(1, 12)]
    ids = _ids(gold)
    bad = refs(ids)
    result, _ = ask(db, "c1", Q3, [find(), get(eleven), bad, bad])
    assert (result.reason, counts(result)) == ("no_fields_result", (4, 3))
    assert "10" in result.detail


def test_case60_unknown_name(db: Path, gold: list[dict[str, Any]]) -> None:
    ids = _ids(gold)
    script = [find(), get(ids, ["supplier", "bogus"]), refs(ids), refs(ids)]
    result, _ = ask(db, "c1", Q3, script)
    assert (result.outcome, result.reason) == ("abstained", "no_fields_result")


@pytest.mark.parametrize("omit", ["total_minor", "currency"])
def test_case61_fields_incomplete(db: Path, gold: list[dict[str, Any]], omit: str) -> None:
    ids = _ids(gold)
    names = [n for n in ("supplier", "total_minor", "currency") if n != omit]
    script = [find(), get(ids, names), refs(ids), refs(ids)]
    result, _ = ask(db, "c1", Q3, script)
    assert (result.reason, counts(result)) == ("fields_incomplete", (4, 3))


def test_case62_nine_documents_fit_the_cap(db: Path, gold: list[dict[str, Any]]) -> None:
    ids = ids_of(docs(gold, "c3", "invoice", "2025-Q2"))
    assert len(ids) == 9
    result, _ = good_for(db, "c3", "Compare invoices for 2025-Q2", ids)
    assert (result.outcome, counts(result)) == ("answered", (3, 3))


def test_case63_other_companys_supplier(db: Path, tmp_path: Path) -> None:
    p = plant(db, tmp_path)
    p.doc("c2", "c2-invoice-901", "invoice", name="Zorblax Imports", date="2024-08-01")
    path = p.done()
    result, _ = ask(path, "c1", "Compare invoices from Zorblax Imports for 2024-Q3", [find()])
    assert (result.outcome, result.reason) == ("abstained", "unresolved_entity")
    assert result.answer is None and "c2-invoice-901" not in result.detail


def _property_names(node: Any) -> list[str]:
    if isinstance(node, dict):
        out = list(node.get("properties", {}))
        for v in node.values():
            out.extend(_property_names(v))
        return out
    if isinstance(node, list):
        return [n for v in node for n in _property_names(v)]
    return []


def test_case64_no_scope_property_in_any_schema() -> None:
    names = _property_names(list(tools.TOOL_SCHEMAS))
    assert names
    assert not [n for n in names if any(w in n for w in ("company", "tenant", "scope", "period"))]


def test_case65_tool_lists_per_shape(db: Path, gold: list[dict[str, Any]]) -> None:
    assert [t["name"] for t in tools.TOOL_SCHEMAS] == [
        "search_text",
        "find_documents",
        "get_fields",
    ]
    ids = _ids(gold)
    _, gw = good_for(db, "c1", Q3, ids)
    assert [t["name"] for t in gw.calls[0]["tools"]] == ["find_documents", "get_fields"]
    script = [call("search_text", query="x"), call("search_text", query="x"), refs(ids), refs(ids)]
    result, gw = ask(db, "c1", Q3, script)
    assert gw.calls[1]["messages"][-1]["content"] == "search_text error: args"
    assert result.outcome == "abstained"


def test_case66_regeneration_limit(db: Path, gold: list[dict[str, Any]]) -> None:
    ids = _ids(gold)
    script = [find(), get(ids), refs([]), refs(ids[1:])]
    result, _ = ask(db, "c1", Q3, script)
    assert (result.reason, counts(result)) == ("missing_documents", (4, 3))


def test_case67_regeneration_recovers_without_tools(db: Path, gold: list[dict[str, Any]]) -> None:
    ids = _ids(gold)
    result, gw = ask(db, "c1", Q3, [find(), get(ids), refs([]), refs(ids)])
    assert (result.outcome, counts(result)) == ("answered", (4, 3))
    last = gw.calls[3]
    assert not last["tools"]
    contents = [m["content"] for m in last["messages"]]
    assert any(c.startswith("to mention:") for c in contents)
    assert any("name:ok total:ok currency:ok" in c for c in contents)
    result, _ = ask(db, "c1", Q3, [find(), get(ids), refs([]), find()])
    assert (result.reason, result.tool_calls) == ("regenerated_tool_request", 3)


def test_case68_a_short_script_is_a_gateway_error(db: Path, gold: list[dict[str, Any]]) -> None:
    ids = _ids(gold)
    result, _ = ask(db, "c1", Q3, [find(), get(ids), refs([])])
    assert (result.outcome, result.reason, result.detail) == (
        "refused",
        "gateway_error",
        "ScriptExhausted",
    )
    assert counts(result) == (3, 3)


def test_case69_token_cap(db: Path, gold: list[dict[str, Any]]) -> None:
    ids = _ids(gold)
    config = load_config().model_copy(update={"token_cap": 25})
    result, _ = ask(db, "c1", Q3, pattern_a(ids), config)
    assert (result.outcome, result.reason) == ("abstained", "cap_tokens")


def test_case70_trace_extractor(db: Path, gold: list[dict[str, Any]]) -> None:
    ids = _ids(gold)
    with capture_logs() as logs:
        ask(db, "c1", Q3, pattern_a(ids))
    spans = [e for e in logs if str(e["event"]).startswith("graph.")]
    assert spans and {e["extractor_version"] for e in spans} == {"rules-1"}
    with capture_logs() as logs:
        ask(db, "c1", "What does the contract with Nobody say about confidential information?", [])
    spans = [e for e in logs if str(e["event"]).startswith("graph.")]
    assert spans and {e["extractor_version"] for e in spans} == {"none"}


def test_case71_release_needs_a_source(
    db: Path, gold: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(UnsourcedAnswer):
        release_answer(QueryState(question="q", shape="fields"))
    source = Source(clause_id="k", contract_id="d", company="c1", counterparty="x")
    assert release_answer(QueryState(question="q", shape="clause", source=[source])) == {
        "outcome": "answered"
    }
    monkeypatch.setattr(graph_module, "parse_fields_reply", lambda _text: [])
    result, _ = good_for(db, "c1", Q3, _ids(gold))
    assert (result.outcome, result.reason) == ("refused", "unsourced_answer")


def test_case72_node_names() -> None:
    assert NODE_NAMES == (
        "check_input",
        "understand_question",
        "resolve_entities",
        "call_model",
        "run_tools",
        "check_output",
        "release_answer",
        "abstain",
    )


def test_case73_a_v1_store_refuses(db: Path, tmp_path: Path) -> None:
    old = tmp_path / "v1.sqlite"
    shutil.copyfile(db, old)
    con = sqlite3.connect(old)
    con.execute("PRAGMA user_version = 1")
    con.commit()
    con.close()
    with pytest.raises(SessionRefused) as info:
        open_scoped_stores(old, CompanyScope(company="c1"))
    assert info.value.reason == "store_unreadable"


def test_case74_comma_total_is_listed_without_a_figure(
    corpus_seed0: Path, tmp_path: Path, gold: list[dict[str, Any]]
) -> None:
    corpus = tmp_path / "corpus"
    shutil.copytree(corpus_seed0 / "corpus", corpus)
    target = docs(gold, "c1", "invoice", "2024-Q3")[0]
    path = corpus / "c1" / "invoice" / f"{target['doc_id']}.txt"
    text = path.read_text("utf-8")
    path.write_text(re.sub(r"Total: .*", "Total: 1234,50 EUR", text), "utf-8")
    store = tmp_path / "e2e.sqlite"
    assert pipeline.main(["--corpus", str(corpus), "--db", str(store)]) == 0
    rows = docs(gold, "c1", "invoice", "2024-Q3")
    result, _ = good_for(store, "c1", Q3, ids_of(rows))
    assert result.outcome == "answered", (result.reason, result.detail)
    text_lines = lines_of(result)
    assert (
        text_lines[1] == f"{name_of(target)} ({target['doc_id']}): total not read with confidence"
    )
    assert text_lines[2:-1] == [fragment(r) for r in rows[1:]]


def test_case75_prompt_pin() -> None:
    assert FIELDS_SYSTEM == (
        "You answer questions about one company's stored invoices or receipts, using only the "
        "tools you are given.\n"
        "Call find_documents first. Then call get_fields for the documents listed under "
        '"to mention" in its result, asking for the name field (supplier or merchant), '
        "total_minor and currency.\n"
        'Reply with JSON only: {"refs": [<document ids>]}.\n'
        'Write no prose and no other key. List each document id under "to mention" exactly '
        "once, exactly as the tool returned it. Code writes the whole answer from stored "
        "values.\n"
        'If you cannot answer from the tool results, reply with {"refs": []}.'
    )
    assert '{"refs": [' in FIELDS_SYSTEM and "Write no prose" in FIELDS_SYSTEM
    assert "placeholder" not in FIELDS_SYSTEM.casefold()
    assert PROMPT_VERSION == "clause-1+fields-1+computation-1"


def test_case76_tool_messages_carry_ids_and_codes_only(
    db: Path, tmp_path: Path, gold: list[dict[str, Any]]
) -> None:
    rows = docs(gold, "c1", "invoice", "2024-Q3")
    ids = ids_of(rows)
    p = plant(db, tmp_path)
    p.field("c1", ids[0], "currency", "EUR", low=True)
    result, gw = ask(p.done(), "c1", Q3, pattern_a(ids))
    assert result.outcome == "answered"
    messages = [m["content"] for m in gw.calls[2]["messages"] if m["role"] == "user"]
    assert messages[1] == "to mention: " + ", ".join(ids)
    lines = messages[2].split("\n")
    pattern = re.compile(r"^\S+ name:(ok|low) total:(ok|low) currency:(ok|low)$")
    assert len(lines) == len(ids) and all(pattern.match(x) for x in lines)
    assert lines[0].endswith("currency:low") and lines[1].endswith("currency:ok")
    blob = unicodedata.normalize("NFC", "\n".join(messages[1:]))
    for r in rows:
        assert name_of(r) not in blob
        assert str(r["fields"]["total_minor"]) not in blob
    result, gw = ask(db, "c1", Q3, [find("receipt"), find(), get(ids), refs(ids)])
    assert gw.calls[1]["messages"][-1]["content"] == "find_documents error: doc_type"
    assert tools.DETAIL_DOC_TYPE not in gw.calls[1]["messages"][-1]["content"]


# --- review IN-001: the code-driven name read counts against the call cap -----------------------


def test_review_in001_name_read_does_not_run_past_the_call_cap(db: Path) -> None:
    cap = read_caps(load_config()).calls
    script = [find("receipt")] * (cap - 1) + [find("invoice")]
    result, _ = ask(db, "c1", Q3, script)
    assert (result.outcome, result.reason) == ("abstained", "cap_calls")
    assert result.tool_calls == cap
