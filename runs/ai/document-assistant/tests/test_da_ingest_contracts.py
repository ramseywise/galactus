"""Slice 1a-iii units: tokeniser, embedder, codec, classifier, parsers, chunker (cases 1 to 10)."""

from __future__ import annotations

import ast
import json
from pathlib import Path
from typing import Any

import pytest
from document_assistant import stores
from document_assistant.config import SHIPPED_CONFIG, BudgetUnreadable, load_config
from document_assistant.gateway import (
    FakeGateway,
    LiveCallsNotApproved,
    RealGateway,
    ReplyUnusable,
    ScriptExhausted,
)
from document_assistant.ingest.chunk import chunk_contract
from document_assistant.ingest.classify import (
    CLASSIFY_PREVIEW_CHARS,
    Classification,
    classify,
    classify_by_rules,
)
from document_assistant.ingest.parse import (
    ParseError,
    check_receipt_like,
    check_workbook,
    decode_document,
    parse_contract,
)
from document_assistant.ingest.pipeline import build_gateway
from document_assistant.records import GatewayResponse, ToolCall

pytest_plugins = ["da_shared_fixtures"]
pytestmark = pytest.mark.usefixtures("_offline")

STORES_SRC = Path(stores.__file__)


# --- case 1 ----------------------------------------------------------------------------------


def test_case01_tokenise() -> None:
    assert stores.tokenise("Résiliation, 30 days: Terminate!") == [
        "résiliation",
        "30",
        "days",
        "terminate",
    ]
    assert stores.tokenise("a_b c") == ["a", "b", "c"]
    assert stores.tokenise("re\u0301siliation") == ["résiliation"]


def test_case01_embed() -> None:
    vec = stores.embed("terminate")
    assert len(vec) == 1024
    assert sum(vec) == 1
    assert vec[843] == 1
    assert stores.embed("terminate terminate")[843] == 2
    assert stores.embed("some text here") == stores.embed("some text here")
    assert stores.embed("re\u0301siliation") == stores.embed("résiliation")
    assert max(stores.embed("terminate " * 70000)) == 65535


def test_case01_cosine() -> None:
    vec = stores.embed("terminate the contract")
    assert abs(stores.cosine(vec, vec) - 1.0) < 1e-12
    assert stores.cosine(stores.embed("terminate"), stores.embed("contract")) == 0.0
    assert stores.cosine(vec, [0] * 1024) == 0.0
    assert stores.cosine([0] * 1024, vec) == 0.0


def test_case01_source_uses_hashlib_and_no_builtin_hash() -> None:
    tree = ast.parse(STORES_SRC.read_text("utf-8"))
    imported = {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    }
    assert "hashlib" in imported
    calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "hash"
    ]
    assert calls == []


# --- case 2 ----------------------------------------------------------------------------------


def test_case02_vector_codec() -> None:
    vec = stores.embed("alpha beta beta")
    blob = stores.encode_vector(vec)
    assert len(blob) == 2048
    assert stores.decode_vector(blob) == vec
    with pytest.raises(ValueError):
        stores.decode_vector(b"\x00" * 10)


# --- case 3 ----------------------------------------------------------------------------------


def test_case03_lexical_score() -> None:
    assert stores.lexical_score(["payment"], {"payment", "x"}) == 1
    assert stores.lexical_score(["terminate"], {"terminated"}) == 1
    assert stores.lexical_score(["end"], {"ending"}) == 0
    assert stores.lexical_score(["payment", "payment", "payment"], {"payment"}) == 1
    assert stores.lexical_score(["alpha"], {"beta"}) == 0
    assert stores.lexical_score(["the", "alpha"], {"the", "alpha"}) == 1  # the stopword is skipped


# --- case 4 ----------------------------------------------------------------------------------

HEADER = "period,revenue_minor,costs_minor,result_minor"


@pytest.mark.parametrize(
    ("text", "suffix", "expected"),
    [
        ("SERVICE AGREEMENT\nx", ".txt", "contract"),
        ("CONTRAT DE PRESTATION\nx", ".txt", "contract"),
        ("INVOICE\nx", ".txt", "invoice"),
        ("FACTURE\nx", ".txt", "invoice"),
        ("RECEIPT\nx", ".txt", "receipt"),
        ("REÇU\nx", ".txt", "receipt"),
        (HEADER + "\n2024-01,1,2,3", ".csv", "workbook"),
        ("RE\u0043\u0327U\nx", ".txt", "receipt"),  # decomposed cedilla, NFC makes it REÇU
        ("invoice\nx", ".txt", None),
        ("MEMORANDUM\nx", ".txt", None),
        ("\nINVOICE", ".txt", None),
        (HEADER + "\n2024-01,1,2,3", ".txt", None),
        ("INVOICE\nx", ".csv", None),
        ("INVOICE\nx", ".md", None),
    ],
)
def test_case04_rules(text: str, suffix: str, expected: str | None) -> None:
    assert classify_by_rules(text, suffix) == expected


# --- case 5 ----------------------------------------------------------------------------------

NOTE = "Meeting notes\nNothing structured here.\n"


def test_case05_gateway_path() -> None:
    gw = FakeGateway([GatewayResponse(text="contract")])
    assert classify(NOTE * 500, ".txt", gw) == Classification("contract", "gateway")
    assert len(gw.calls) == 1
    assert len(gw.calls[0]["messages"][0]["content"]) <= CLASSIFY_PREVIEW_CHARS
    assert gw.calls[0]["tools"] is None
    assert classify(NOTE, ".txt", FakeGateway([GatewayResponse(text=" Invoice. ")])).doc_type == (
        "invoice"
    )


@pytest.mark.parametrize(
    "reply",
    [
        GatewayResponse(text="other"),
        GatewayResponse(text="banana"),
        GatewayResponse(text=""),
        GatewayResponse(text="invoice", tool_call=ToolCall(name="x")),
    ],
)
def test_case05_unusable_replies(reply: GatewayResponse) -> None:
    with pytest.raises(ReplyUnusable):
        classify(NOTE, ".txt", FakeGateway([reply]))


def test_case05_rules_never_call_the_gateway() -> None:
    gw = FakeGateway([])  # a call would raise ScriptExhausted
    assert classify("INVOICE\nx", ".txt", gw).source == "rules"
    assert gw.calls == []
    with pytest.raises(ScriptExhausted):
        classify(NOTE, ".txt", gw)


def test_case05_real_gateway_refuses_before_building_a_client() -> None:
    built: list[int] = []

    def factory(**kwargs: Any) -> Any:
        built.append(1)
        raise AssertionError("must not be called")

    gw = RealGateway(load_config(), client_factory=factory)
    with pytest.raises(LiveCallsNotApproved):
        classify(NOTE, ".txt", gw)
    assert built == []


def test_case05_config_without_cap_raises_budget_unreadable(tmp_path: Path) -> None:
    cfg = {k: v for k, v in SHIPPED_CONFIG.items() if k != "live_cap_usd"}
    path = tmp_path / "cfg.json"
    path.write_text(json.dumps(cfg), "utf-8")
    with pytest.raises(BudgetUnreadable):
        build_gateway(path)


# --- case 6 ----------------------------------------------------------------------------------

EN_CONTRACT = """SERVICE AGREEMENT
Contract: t-contract-001
Counterparty: Foo Bar Ltd
Signed by: Someone
Effective date: 2025-01-01

[t-contract-001-k01] Termination
Either party may terminate this agreement.

[t-contract-001-k02] Payment terms
Each invoice is payable within 30 days.
"""

FR_CONTRACT = """CONTRAT DE PRESTATION
Contrat: t-contract-002
Contrepartie: Société Exemple SA
Signé par: Quelqu'un

[t-contract-002-k01] Résiliation
Chaque partie peut résilier le présent contrat.
"""


def test_case06_parse_english() -> None:
    for text in (EN_CONTRACT, EN_CONTRACT + "\n\n"):
        parsed = parse_contract(text)
        assert (parsed.contract_id, parsed.counterparty, parsed.language) == (
            "t-contract-001",
            "Foo Bar Ltd",
            "en",
        )
        assert [(c.clause_id, c.title, c.ordinal) for c in parsed.clauses] == [
            ("t-contract-001-k01", "Termination", 1),
            ("t-contract-001-k02", "Payment terms", 2),
        ]
        assert parsed.clauses[1].text == "Each invoice is payable within 30 days."


def test_case06_parse_french() -> None:
    parsed = parse_contract(FR_CONTRACT)
    assert (parsed.contract_id, parsed.counterparty, parsed.language) == (
        "t-contract-002",
        "Société Exemple SA",
        "fr",
    )
    assert parsed.clauses[0].title == "Résiliation"


# --- case 7 ----------------------------------------------------------------------------------


def _edit(old: str, new: str, base: str = EN_CONTRACT) -> str:
    assert old in base
    return base.replace(old, new, 1)


BAD_CONTRACTS = {
    "wrong title": _edit("SERVICE AGREEMENT", "SERVICE AGREEMENTS"),
    "no blank after header": "SERVICE AGREEMENT\nContract: t-contract-001\nCounterparty: X Ltd\n",
    "missing counterparty": _edit("Counterparty: Foo Bar Ltd\n", ""),
    "duplicate counterparty": _edit(
        "Counterparty: Foo Bar Ltd\n", "Counterparty: Foo Bar Ltd\nCounterparty: Foo Bar Ltd\n"
    ),
    "empty counterparty": _edit("Counterparty: Foo Bar Ltd", "Counterparty: "),
    "three line block": _edit("agreement.\n", "agreement.\nextra line\n"),
    "one line block": _edit("Either party may terminate this agreement.\n", ""),
    "double blank": _edit("agreement.\n\n[", "agreement.\n\n\n["),
    "foreign id": _edit("[t-contract-001-k02]", "[x-contract-009-k02]"),
    "duplicate clause": _edit("[t-contract-001-k02]", "[t-contract-001-k01]"),
    "text starts with bracket": _edit("Each invoice", "[Each invoice"),
    # The last line is spaces, not empty: trailing newlines are stripped before the split,
    # so only a whitespace line can be the blank after the header with nothing behind it.
    "no clause": "SERVICE AGREEMENT\nContract: t-contract-001\nCounterparty: X Ltd\n   \n",
    "en title with Contrat": _edit("Contract: t-contract-001", "Contrat: t-contract-001"),
    "en title with Contrepartie": _edit("Counterparty: Foo", "Contrepartie: Foo"),
    "fr title with Contract": _edit(
        "Contrat: t-contract-002", "Contract: t-contract-002", FR_CONTRACT
    ),
    "fr title with Counterparty": _edit("Contrepartie: Soc", "Counterparty: Soc", FR_CONTRACT),
}


@pytest.mark.parametrize("name", list(BAD_CONTRACTS))
def test_case07_parse_contract_rejects(name: str) -> None:
    with pytest.raises(ParseError):
        parse_contract(BAD_CONTRACTS[name])


@pytest.mark.parametrize(
    ("name", "message"),
    [("no clause", "no clause"), ("no blank after header", "no blank line after the header")],
)
def test_case07_rejects_for_the_named_reason(name: str, message: str) -> None:
    # Two inputs that differ by one whitespace line; each must fail at its own branch.
    with pytest.raises(ParseError, match=f"^{message}$"):
        parse_contract(BAD_CONTRACTS[name])


def test_case07_decode_document() -> None:
    with pytest.raises(UnicodeDecodeError):
        decode_document(b"\xff\xfe")
    for raw in (b"", b"  \n", b"abc\x00def"):
        with pytest.raises(ParseError):
            decode_document(raw)
    assert decode_document(b"\xef\xbb\xbfhello\r\nworld\r\n") == "hello\nworld\n"


# --- case 8 ----------------------------------------------------------------------------------

INVOICE = """INVOICE
Invoice number: INV-0001
Supplier: Foo SA

monitor stand; 5; 396.11
keyboard; 8; 549.81

Total: 6379.03 EUR
"""
FACTURE = INVOICE.replace("INVOICE", "FACTURE").replace("Supplier", "Fournisseur")
RECEIPT = "RECEIPT\nMerchant: Foo SA\n\ncoffee; 1; 2.50\n\nTotal: 2.50 EUR\n"


def test_case08_receipt_like_accepts() -> None:
    for text in (INVOICE, FACTURE, RECEIPT):
        check_receipt_like(text)


@pytest.mark.parametrize(
    "text",
    [
        INVOICE.replace("Total: 6379.03 EUR\n", ""),
        INVOICE.replace("Total: 6379.03 EUR", "Total: 12 EUR"),
        "INVOICE\nSupplier: Foo SA\n\nTotal: 12.00 EUR\n",
    ],
)
def test_case08_receipt_like_rejects(text: str) -> None:
    with pytest.raises(ParseError):
        check_receipt_like(text)


def test_case08_workbook() -> None:
    rows = "\n".join(f"2024-{m:02d},100,50,50" for m in range(1, 13))
    check_workbook(f"{HEADER}\n{rows}\n")
    for bad in (
        "period,revenue,costs,result\n2024-01,1,2,3\n",
        HEADER + "\n",
        HEADER + "\n2024-01,1,2\n",
        HEADER + "\n2024-01,1,two,3\n",
    ):
        with pytest.raises(ParseError):
            check_workbook(bad)


# --- case 9 ----------------------------------------------------------------------------------


def test_case09_chunk_contract() -> None:
    parsed = parse_contract(EN_CONTRACT)
    records = chunk_contract(parsed)
    assert [r.ordinal for r in records] == [1, 2]
    assert [r.clause_id for r in records] == ["t-contract-001-k01", "t-contract-001-k02"]
    for record, clause in zip(records, parsed.clauses, strict=True):
        assert (record.title, record.text) == (clause.title, clause.text)
        assert record.counterparty == "Foo Bar Ltd"
        assert record.contract_id == "t-contract-001"


# --- case 10 ---------------------------------------------------------------------------------


def test_case10_every_generated_document(corpus_seed0: Path) -> None:
    gold = json.loads((corpus_seed0 / "gold" / "documents.json").read_text("utf-8"))
    assert len(gold) == 300
    contracts = others = 0
    for record in gold:
        path = corpus_seed0 / record["path"]
        text = decode_document(path.read_bytes())
        if record["type"] == "contract":
            contracts += 1
            parsed = parse_contract(text)
            assert parsed.counterparty == record["counterparty"]
            assert [c.clause_id for c in parsed.clauses] == [
                c["clause_id"] for c in record["clauses"]
            ]
            for clause, want in zip(parsed.clauses, record["clauses"], strict=True):
                assert (clause.title, clause.text) == (want["title"], want["text"])
            chunks = chunk_contract(parsed)
            assert [(c.clause_id, c.title, c.text) for c in chunks] == [
                (c["clause_id"], c["title"], c["text"]) for c in record["clauses"]
            ]
        else:
            others += 1
            if record["type"] == "workbook":
                check_workbook(text)
            else:
                check_receipt_like(text)
            assert classify_by_rules(text, path.suffix) == record["type"]
    assert (contracts, others) == (45, 255)
