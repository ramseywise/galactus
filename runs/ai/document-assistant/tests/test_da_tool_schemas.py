"""Slice 1b-i: the tool, its schema and the source scans (cases 1 to 9, 56, 59, 62, 63, 65).

This file also holds the shared tiny store and reply helpers; `test_da_output_checks.py` and
`test_da_graph.py` import them from here (no `conftest.py`, no extra file).
"""

from __future__ import annotations

import ast
import json
from pathlib import Path
from typing import Any

import pytest
from document_assistant.query.input_checks import resolve
from document_assistant.records import CompanyScope, GatewayResponse, ToolCall
from document_assistant.stores import ScopedStores, ScopeUnreadable, Stores, StoreWriter
from document_assistant.tools import TOOL_SCHEMAS, ToolResult, run_tool
from pydantic import ValidationError

pytest_plugins = ["da_shared_fixtures"]
pytestmark = pytest.mark.usefixtures("_offline")

DA_ROOT = Path(__file__).resolve().parents[1]
SRC = DA_ROOT / "src" / "document_assistant"

# --- shared tiny store and reply helpers (imported by the other two new test files) ----------

POMERELLE = "Pomerelle Dask SAS"
VOSS = "Quadrille Voss GmbH"
ORSAVIK = "Orsavik Merreau SA"
K01_TEXT = (
    "Each party keeps all confidential information of the other party secret and uses it "
    "only for this agreement."
)
K02_TEXT = (
    "Either party may terminate this agreement by giving 45 days written notice to the other party."
)
VOSS_TEXT = (
    "Either party may terminate this agreement by giving 30 days written notice to the other party."
)
ORSAVIK_TEXT = (
    "Either party may terminate this agreement by giving 60 days written notice to the other party."
)
Q_CONF = "What does the contract with Pomerelle Dask SAS say about confidential information?"
Q_TERM = "What does the contract with Pomerelle Dask SAS say about termination notice?"
Q_NOTICE = "How many days notice to terminate the contract with Pomerelle Dask SAS?"


def add_contract(
    w: StoreWriter,
    company: str,
    doc_id: str,
    counterparty: str,
    clauses: list[tuple[str, str]],
) -> None:
    """clauses: (title, text); clause ids are `<doc_id>-k01`, `-k02`, ..."""
    w.add_document(
        company=company,
        doc_id=doc_id,
        doc_type="contract",
        path=f"{company}/contract/{doc_id}.txt",
        raw_text="x",
        counterparty=counterparty,
    )
    for i, (title, text) in enumerate(clauses, start=1):
        w.add_chunk(
            company=company,
            doc_id=doc_id,
            clause_id=f"{doc_id}-k{i:02d}",
            ordinal=i,
            counterparty=counterparty,
            title=title,
            text=text,
        )


def build_tiny_store(tmp_path: Path, name: str = "tiny.sqlite") -> Path:
    path = tmp_path / name
    with StoreWriter(path) as w:
        add_contract(
            w,
            "c1",
            "c1-contract-001",
            POMERELLE,
            [("Confidentiality", K01_TEXT), ("Termination", K02_TEXT)],
        )
        add_contract(w, "c1", "c1-contract-002", VOSS, [("Termination", VOSS_TEXT)])
        add_contract(w, "c2", "c2-contract-001", ORSAVIK, [("Termination", ORSAVIK_TEXT)])
    return path


def handle(db: Path, company: str) -> ScopedStores:
    return Stores(db)._for_scope(CompanyScope(company=company))


def search(query: str, tokens: int = 100) -> GatewayResponse:
    return GatewayResponse(
        text="",
        tool_call=ToolCall(name="search_text", arguments={"query": query}),
        tokens=tokens,
    )


def reply(answer: str, quote: str, tokens: int = 100) -> GatewayResponse:
    return GatewayResponse(text=json.dumps({"answer": answer, "quote": quote}), tokens=tokens)


def answer(text: str, tokens: int = 100) -> GatewayResponse:
    return reply(text, text, tokens)


def reply_raw(obj: Any, tokens: int = 100) -> GatewayResponse:
    return GatewayResponse(text=json.dumps(obj), tokens=tokens)


@pytest.fixture
def tiny_db(tmp_path: Path) -> Path:
    return build_tiny_store(tmp_path)


class _RaisingStore:
    """A handle stand-in whose every method fails the test if it is called."""

    def __getattr__(self, name: str) -> Any:
        def _boom(*args: Any, **kwargs: Any) -> Any:
            raise AssertionError(f"the store was called: {name}")

        return _boom


# --- case 1 ----------------------------------------------------------------------------------


def property_names(node: Any) -> list[str]:
    names: list[str] = []
    if isinstance(node, dict):
        props = node.get("properties")
        if isinstance(props, dict):
            names.extend(props)
        for value in node.values():
            names.extend(property_names(value))
    elif isinstance(node, list):
        for value in node:
            names.extend(property_names(value))
    return names


def forbidden_names(names: list[str]) -> list[str]:
    return [n for n in names if any(w in n.lower() for w in ("company", "tenant", "scope"))]


def test_case1_schema() -> None:
    assert [s["name"] for s in TOOL_SCHEMAS] == ["search_text", "find_documents", "get_fields"]
    schema = TOOL_SCHEMAS[0]["input_schema"]
    assert schema["required"] == ["query"]
    assert schema["additionalProperties"] is False
    assert forbidden_names(property_names(list(TOOL_SCHEMAS))) == []


def test_case1_walker_can_fail() -> None:
    planted = [
        {
            "name": "x",
            "input_schema": {"type": "object", "properties": {"company_id": {"type": "string"}}},
        }
    ]
    assert forbidden_names(property_names(planted)) == ["company_id"]


# --- cases 2 to 8 ----------------------------------------------------------------------------


def test_case2_ok(tiny_db: Path) -> None:
    h = handle(tiny_db, "c1")
    result = run_tool(
        "search_text", {"query": "confidential information"}, h, counterparty=POMERELLE
    )
    assert result.status == "ok"
    assert [c.clause_id for c in result.data] == ["c1-contract-001-k01"]
    assert result.source == ["c1-contract-001-k01"]
    assert result.detail == ""
    with pytest.raises(ValidationError):
        result.status = "error"  # type: ignore[misc]


@pytest.mark.parametrize("key", ["company", "scope", "tenant", "zzqv"])
def test_case3_extra_argument_refused_store_not_called(key: str) -> None:
    result = run_tool(
        "search_text", {"query": "terminate", key: "c2"}, _RaisingStore(), counterparty=POMERELLE
    )  # type: ignore[arg-type]
    assert result.status == "error"
    assert key in result.detail
    assert result.data == []


@pytest.mark.parametrize(
    "arguments",
    [
        {},
        {"query": 5},
        {"query": "  "},
        {"query": "terminate", "k": 0},
        {"query": "terminate", "k": 11},
        {"query": "terminate", "k": True},
        {"query": "terminate", "k": "3"},
        {"query": "terminate", "k": 2.5},
    ],
)
def test_case4_argument_validation_errors(tiny_db: Path, arguments: dict[str, Any]) -> None:
    h = handle(tiny_db, "c1")
    assert run_tool("search_text", arguments, h, counterparty=POMERELLE).status == "error"


def test_case4_k_bounds_and_default(tiny_db: Path) -> None:
    h = handle(tiny_db, "c1")
    ten = run_tool("search_text", {"query": "party agreement", "k": 10}, h, counterparty=POMERELLE)
    assert ten.status == "ok"
    one = run_tool("search_text", {"query": "party agreement", "k": 1}, h, counterparty=POMERELLE)
    assert one.status == "ok" and len(one.data) == 1
    default = run_tool("search_text", {"query": "party agreement"}, h, counterparty=POMERELLE)
    assert default.status == "ok" and 1 <= len(default.data) <= 5


def test_case5_unknown_tool_and_bad_arguments(tiny_db: Path) -> None:
    h = handle(tiny_db, "c1")
    unknown = run_tool("no_such_tool", {"query": "x"}, h, counterparty=POMERELLE)
    assert unknown.status == "error" and "no_such_tool" in unknown.detail
    for bad in (None, []):
        result = run_tool("search_text", bad, h, counterparty=POMERELLE)  # type: ignore[arg-type]
        assert result.status == "error"


def test_case6_tenancy_through_the_tool(tiny_db: Path) -> None:
    c2 = handle(tiny_db, "c2")
    own = run_tool("search_text", {"query": "terminate"}, c2, counterparty=ORSAVIK)
    assert own.status == "ok" and own.data
    assert all(c.company == "c2" for c in own.data)
    c1 = handle(tiny_db, "c1")
    foreign = run_tool("search_text", {"query": "terminate"}, c1, counterparty=ORSAVIK)
    assert foreign.status == "ok" and foreign.data == []
    mine = run_tool("search_text", {"query": "terminate"}, c1, counterparty=POMERELLE)
    assert mine.data and all(c.company != "c2" for c in mine.data)


def test_case7_source_order(tiny_db: Path) -> None:
    h = handle(tiny_db, "c1")
    result = run_tool("search_text", {"query": "party agreement"}, h, counterparty=POMERELLE)
    assert len(result.data) >= 2
    assert result.source == [c.clause_id for c in result.data]


def test_case8_a_check_that_cannot_run_refuses() -> None:
    bare = object.__new__(ScopedStores)
    with pytest.raises(ScopeUnreadable):
        run_tool("search_text", {"query": "terminate"}, bare, counterparty=POMERELLE)


# --- case 9 ----------------------------------------------------------------------------------


def imported_roots(source: str) -> set[str]:
    roots: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            roots.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            roots.add(node.module.split(".")[0])
        elif (
            isinstance(node, ast.Call)
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[0].value, str)
        ):
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
            if name in {"import_module", "__import__"}:
                roots.add(node.args[0].value.split(".")[0])
    return roots


def test_case9_layering_of_third_party_imports() -> None:
    files = sorted(SRC.rglob("*.py"))
    assert any(p.name == "tools.py" for p in files)
    for path in files:
        rel = path.relative_to(SRC).as_posix()
        roots = imported_roots(path.read_text("utf-8"))
        if rel != "query/graph.py":
            assert "langgraph" not in roots, rel
        if rel != "gateway.py":
            assert "anthropic" not in roots, rel


# --- case 56 ---------------------------------------------------------------------------------

CLIENT_NAMES = {"Anthropic", "AsyncAnthropic", "client_factory", "RealGateway"}


def client_leaks(source: str) -> list[str]:
    """Problems that would let `query/` build or reach a model client."""
    found: list[str] = []
    if "anthropic" in imported_roots(source):
        found.append("imports anthropic")
    for node in ast.walk(ast.parse(source)):
        names: list[str] = []
        if isinstance(node, ast.Name):
            names.append(node.id)
        elif isinstance(node, ast.Attribute):
            names.append(node.attr)
        elif isinstance(node, ast.alias):
            names.extend([node.name.split(".")[-1], node.asname or ""])
        elif isinstance(node, ast.keyword) and node.arg:
            names.append(node.arg)
        found.extend(f"names {n}" for n in names if n in CLIENT_NAMES)
    return found


def gateway_attributes(source: str) -> set[str]:
    return {
        n.attr
        for n in ast.walk(ast.parse(source))
        if isinstance(n, ast.Attribute)
        and isinstance(n.value, ast.Name)
        and n.value.id == "gateway"
    }


def test_case56_no_model_client_under_query() -> None:
    files = sorted((SRC / "query").glob("*.py"))
    assert {p.name for p in files} >= {"graph.py", "session.py", "state.py"}
    for path in files:
        assert client_leaks(path.read_text("utf-8")) == [], path.name
    assert gateway_attributes((SRC / "query" / "graph.py").read_text("utf-8")) == {"complete"}


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("import anthropic\n", ["imports anthropic"]),
        ("from anthropic import Anthropic\n", ["imports anthropic", "names Anthropic"]),
        ("f(client_factory=None)\n", ["names client_factory"]),
        ('anthropic = __import__("anthropic")\n', ["imports anthropic"]),
    ],
)
def test_case56_scan_can_fail(source: str, expected: list[str]) -> None:
    assert sorted(client_leaks(source)) == sorted(expected)


# --- case 59 (tool rows) ---------------------------------------------------------------------


def build_planted_store(tmp_path: Path) -> Path:
    path = tmp_path / "planted.sqlite"
    with StoreWriter(path) as w:
        add_contract(w, "c1", "c1-contract-001", POMERELLE, [("Termination", K02_TEXT)])
        add_contract(
            w,
            "c1",
            "c1-contract-002",
            VOSS,
            [("Termination notice", "Terminate notice, terminate notice: terminate with notice.")]
            * 6,
        )
    return path


def test_case59_restriction_happens_before_ranking(tmp_path: Path) -> None:
    h = handle(build_planted_store(tmp_path), "c1")
    top = h.search_chunks("terminate notice", 5)
    assert len(top) == 5
    assert all(c.counterparty != POMERELLE for c in top)  # a filter after the top 5 would empty it
    ours = run_tool("search_text", {"query": "terminate notice"}, h, counterparty=POMERELLE)
    assert ours.status == "ok" and ours.source == ["c1-contract-001-k01"]
    one = run_tool("search_text", {"query": "terminate notice", "k": 1}, h, counterparty=POMERELLE)
    assert one.source == ["c1-contract-001-k01"]
    voss = run_tool("search_text", {"query": "terminate notice", "k": 10}, h, counterparty=VOSS)
    assert len(voss.data) == 6 and all(c.counterparty == VOSS for c in voss.data)
    nobody = run_tool("search_text", {"query": "terminate notice"}, h, counterparty="Nobody SA")
    assert nobody.status == "ok" and nobody.data == []


# --- case 62 ---------------------------------------------------------------------------------


def test_case62_counterparty_is_required() -> None:
    with pytest.raises(TypeError):
        run_tool("search_text", {"query": "terminate"}, _RaisingStore())  # type: ignore[call-arg,arg-type]


@pytest.mark.parametrize("bad", [None, "", "   ", 5, ["Pomerelle Dask SAS"]])
def test_case62_blank_counterparty_is_an_error_and_store_untouched(bad: Any) -> None:
    result = run_tool("search_text", {"query": "terminate"}, _RaisingStore(), counterparty=bad)  # type: ignore[arg-type]
    assert result.status == "error"
    assert result.detail == "counterparty is required: a non-blank str"
    assert result.data == []


def attribute_names(source: str) -> set[str]:
    return {n.attr for n in ast.walk(ast.parse(source)) if isinstance(n, ast.Attribute)}


def test_case62_tool_module_never_searches_company_wide() -> None:
    assert "search_chunks" not in attribute_names((SRC / "tools.py").read_text("utf-8"))
    assert "search_chunks" in attribute_names("def f(s):\n    return s.search_chunks('q', 5)\n")


# --- case 63 (tool rows) ---------------------------------------------------------------------


def test_case63_query_with_no_tokens_is_a_tool_error(tiny_db: Path) -> None:
    h = handle(tiny_db, "c1")
    result = run_tool("search_text", {"query": "?!"}, h, counterparty=POMERELLE)
    assert result.status == "error"
    assert result.detail == "query has no searchable tokens"
    stop = run_tool("search_text", {"query": "the of"}, h, counterparty=POMERELLE)
    assert stop.status == "ok" and stop.data == []


def test_tool_result_type() -> None:
    assert ToolResult.model_config.get("frozen") is True


# --- case 65 ---------------------------------------------------------------------------------


def _within_supplier_ids(h: ScopedStores, question: str, entity: str) -> list[str]:
    result = run_tool("search_text", {"query": question, "k": 5}, h, counterparty=entity)
    assert result.status == "ok"
    return result.source


def test_case65_within_supplier_ranking_equals_the_filtered_search(
    corpus_seed0: Path, ingested_seed0: Any
) -> None:
    rows = json.loads((corpus_seed0 / "gold" / "questions.json").read_text("utf-8"))
    handles = {c: handle(ingested_seed0.db, c) for c in ("c1", "c2", "c3")}
    ran = 0
    for row in rows:
        h = handles[row["company"]]
        entity = resolve(row["question"], h.counterparties()).entity
        expected = [
            c.clause_id for c in h.search_chunks(row["question"], 50) if c.counterparty == entity
        ][:5]
        assert _within_supplier_ids(h, row["question"], entity) == expected
        ran += 1
    assert ran == 120


def test_case65_can_fail_with_a_ranking_by_clause_id_only(
    corpus_seed0: Path, ingested_seed0: Any
) -> None:
    rows = json.loads((corpus_seed0 / "gold" / "questions.json").read_text("utf-8"))
    differs = 0
    for row in rows:
        h = handle(ingested_seed0.db, row["company"])
        entity = resolve(row["question"], h.counterparties()).entity
        real = _within_supplier_ids(h, row["question"], entity)
        planted = sorted(real)
        differs += real != planted
    assert differs >= 1
