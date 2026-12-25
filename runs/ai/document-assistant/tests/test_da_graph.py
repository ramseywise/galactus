"""Slice 1b-i: the query graph, the session and the CLI (cases 16 to 46, 48, 50 and on)."""

from __future__ import annotations

import ast
import json
import re
import subprocess
import sys
from collections import Counter
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import pytest
from document_assistant import cli, records
from document_assistant.config import (
    Config,
    LiveBudgetExceeded,
    ReplyUnusable,
    load_config,
)
from document_assistant.gateway import FakeGateway, RealGateway
from document_assistant.query import graph as graph_module
from document_assistant.query import session
from document_assistant.query.graph import (
    NODE_NAMES,
    SYSTEM_PROMPT,
    UnsourcedAnswer,
    abstain,
    build_graph,
    release_answer,
    run_query,
)
from document_assistant.query.output_checks import Verdict
from document_assistant.query.session import SessionRefused, open_scoped_stores
from document_assistant.query.state import QueryResult, QueryState, Source
from document_assistant.records import CompanyScope, GatewayResponse, ToolCall
from document_assistant.stores import ScopedStores, StoreWriter
from document_assistant.tools import SEARCH_TEXT_SCHEMA
from pydantic import BaseModel
from structlog.testing import capture_logs
from test_da_tenancy import (
    SESSION_WIRING_IDENTIFIERS,
    SESSION_WIRING_MODULES,
    scan_scope_access,
)
from test_da_tool_schemas import (
    K01_TEXT,
    K02_TEXT,
    POMERELLE,
    Q_CONF,
    Q_NOTICE,
    Q_TERM,
    VOSS_TEXT,
    add_contract,
    answer,
    build_planted_store,
    build_tiny_store,
    handle,
    reply,
    reply_raw,
    search,
)

pytest_plugins = ["da_shared_fixtures"]
pytestmark = pytest.mark.usefixtures("_offline")

SRC = Path(__file__).resolve().parents[1] / "src" / "document_assistant"
FORBIDDEN_FIELD_WORDS = ("company", "tenant", "scope")


def forbidden_fields(model: type[BaseModel]) -> list[str]:
    return [n for n in model.model_fields if any(w in n.lower() for w in FORBIDDEN_FIELD_WORDS)]


# --- case 35 ---------------------------------------------------------------------------------


def test_case35_state_carries_no_company() -> None:
    assert "company" not in QueryState.model_fields
    assert forbidden_fields(QueryState) == []


def test_case35_helper_can_fail() -> None:
    class Planted(BaseModel):
        company: str

    assert forbidden_fields(Planted) == ["company"]


# --- case 37 ---------------------------------------------------------------------------------


@pytest.mark.parametrize("bad", [None, "c1", object()], ids=["none", "str", "object"])
def test_case37_a_scope_that_is_not_a_companyscope_is_refused(tmp_path: Path, bad: object) -> None:
    db = build_tiny_store(tmp_path)
    with pytest.raises(SessionRefused) as info:
        open_scoped_stores(db, bad)  # type: ignore[arg-type]
    assert info.value.reason == "scope_unreadable"


def test_case37_missing_db_and_a_good_handle(tmp_path: Path) -> None:
    with pytest.raises(SessionRefused) as info:
        open_scoped_stores(tmp_path / "missing.sqlite", CompanyScope(company="c1"))
    assert info.value.reason == "store_unreadable"
    handle = open_scoped_stores(build_tiny_store(tmp_path), CompanyScope(company="c1"))
    assert handle.count_documents() == 2
    assert session.CompanyScope is records.CompanyScope
    source = (SRC / "query" / "session.py").read_text("utf-8")
    assert "class CompanyScope" not in source
    tree = ast.parse(source)
    assert not [n for n in ast.walk(tree) if _is_call_of(n, "CompanyScope")]


def _is_call_of(node: ast.AST, name: str) -> bool:
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    return (isinstance(func, ast.Name) and func.id == name) or (
        isinstance(func, ast.Attribute) and func.attr == name
    )


# --- case 43 ---------------------------------------------------------------------------------

DERIVERS = {"model_validate", "model_construct", "model_copy"}


def _parents(tree: ast.AST) -> dict[int, ast.AST]:
    return {
        id(child): parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)
    }


def _enclosing_params(node: ast.AST, parents: dict[int, ast.AST]) -> set[str] | None:
    current: ast.AST | None = parents.get(id(node))
    while current is not None:
        if isinstance(current, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda):
            args = current.args
            return {a.arg for a in [*args.posonlyargs, *args.args, *args.kwonlyargs]}
        current = parents.get(id(current))
    return None


def scan_session_wiring(root: Path) -> list[tuple[str, str]]:
    """The narrow form of the `_for_scope` exemption (Conflict 3b, FA-021, FA-032)."""
    found: list[tuple[str, str]] = []
    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(root).as_posix()
        if not rel.startswith("query/"):
            continue
        tree = ast.parse(path.read_text("utf-8"))
        parents = _parents(tree)
        is_session = rel == "query/session.py"
        for node in ast.walk(tree):
            if _is_call_of(node, "CompanyScope"):
                found.append((rel, "constructs CompanyScope under query/"))
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                receiver = node.func.value
                on_scope_class = (
                    isinstance(receiver, ast.Name | ast.Attribute)
                    and (receiver.id if isinstance(receiver, ast.Name) else receiver.attr)
                    == "CompanyScope"
                )
                if node.func.attr in DERIVERS and (on_scope_class or is_session):
                    found.append((rel, f"derives a scope via {node.func.attr}"))
            if isinstance(node, ast.alias) and (
                node.name == "*"
                or (node.asname is not None and (is_session or node.name == "CompanyScope"))
            ):
                found.append((rel, "aliased or star import"))
            if is_session and _rebinds_parameter(node, parents):
                found.append((rel, "rebinds a parameter"))
            if is_session and isinstance(node, ast.keyword) and node.arg == "update":
                found.append((rel, "keyword update"))
            if is_session and isinstance(node, ast.Name | ast.Attribute):
                ident = node.id if isinstance(node, ast.Name) else node.attr
                if ident == "_for_scope" and not _bare_parameter_call(node, parents):
                    found.append((rel, "_for_scope is not called with a bare parameter"))
    return sorted(set(found))


def _rebinds_parameter(node: ast.AST, parents: dict[int, ast.AST]) -> bool:
    if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store | ast.Del):
        name = node.id
    elif isinstance(node, ast.ExceptHandler) and node.name:
        name = node.name
    else:
        return isinstance(node, ast.Global | ast.Nonlocal)
    return name in (_enclosing_params(node, parents) or set())


def _bare_parameter_call(node: ast.AST, parents: dict[int, ast.AST]) -> bool:
    call = parents.get(id(node))
    if not isinstance(call, ast.Call) or call.func is not node:
        return False
    if len(call.args) != 1 or call.keywords:
        return False
    arg = call.args[0]
    params = _enclosing_params(call, parents)
    return isinstance(arg, ast.Name) and params is not None and arg.id in params


def plant(root: Path, files: dict[str, str]) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "stores.py").write_text("class ScopedStores: ...\n", "utf-8")
    for rel, source in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(source, "utf-8")
    return root


def test_case43_the_allowlist_and_the_real_src() -> None:
    assert frozenset({"query/session.py"}) == SESSION_WIRING_MODULES
    assert frozenset({"_for_scope"}) == SESSION_WIRING_IDENTIFIERS
    assert scan_scope_access(SRC) == []
    assert scan_session_wiring(SRC) == []
    named = [
        p.relative_to(SRC).as_posix()
        for p in sorted(SRC.rglob("*.py"))
        if "_for_scope" in p.read_text("utf-8")
    ]
    assert named == ["query/session.py", "stores.py"]


ALLOWED = (
    "from pkg.stores import ScopedStores, Stores\n\n\n"
    "def open_it(db_path, scope) -> ScopedStores:\n"
    "    h: ScopedStores = Stores(db_path)._for_scope(scope)\n"
    "    return h\n"
)


def test_case43_scope_access_scan_can_fail(tmp_path: Path) -> None:
    def scan(name: str, source: str, rel: str = "query/session.py") -> list[tuple[str, str]]:
        return scan_scope_access(plant(tmp_path / name, {rel: source}))

    assert scan("a", "def f(s, sc):\n    return s._for_scope(sc)\n", "query/other.py") == [
        ("query/other.py", "names _for_scope")
    ]
    assert scan("b", ALLOWED) == []
    assert scan("c", "r = stores._make_runner(1, 2)\n") == [
        ("query/session.py", "names _make_runner")
    ]
    assert scan("d", "from pkg.stores import _make_runner\n") == [
        ("query/session.py", "imports _make_runner")
    ]
    assert scan("e", "from pkg.stores import _scoped_stores\n") == [
        ("query/session.py", "imports _scoped_stores")
    ]
    assert scan("f", "from pkg.stores import ScopedStores\nx = ScopedStores(1, 2)\n") == [
        ("query/session.py", "uses ScopedStores outside an annotation")
    ]


def test_case43_narrow_form_scan(tmp_path: Path) -> None:
    def scan(name: str, source: str, rel: str = "query/session.py") -> list[tuple[str, str]]:
        return scan_session_wiring(plant(tmp_path / name, {rel: source}))

    s = "query/session.py"
    bare = "_for_scope is not called with a bare parameter"
    assert scan("allowed", ALLOWED) == []
    assert scan(
        "ctor",
        "def f(db_path):\n    return Stores(db_path)._for_scope(CompanyScope(company='c2'))\n",
    ) == [(s, bare), (s, "constructs CompanyScope under query/")]
    assert scan("literal", "def f(db_path):\n    return Stores(db_path)._for_scope('c2')\n") == [
        (s, bare)
    ]
    assert scan(
        "global", "SCOPE = 1\n\n\ndef f(db_path):\n    return Stores(db_path)._for_scope(SCOPE)\n"
    ) == [(s, bare)]
    assert scan(
        "kw", "def f(db_path, scope):\n    return Stores(db_path)._for_scope(scope=scope)\n"
    ) == [(s, bare)]
    assert scan("notcall", "f = Stores(db_path)._for_scope\n") == [(s, bare)]
    assert scan("other", "x = CompanyScope(company='c1')\n", "query/other.py") == [
        ("query/other.py", "constructs CompanyScope under query/")
    ]


def test_case43_derived_scopes_are_reported(tmp_path: Path) -> None:
    def scan(name: str, source: str, rel: str) -> list[tuple[str, str]]:
        return scan_session_wiring(plant(tmp_path / name, {rel: source}))

    s, o = "query/session.py", "query/other.py"
    assert scan("v", "x = CompanyScope.model_validate({'company': 'c2'})\n", s) == [
        (s, "derives a scope via model_validate")
    ]
    assert scan("c", "x = CompanyScope.model_construct(company='c2')\n", s) == [
        (s, "derives a scope via model_construct")
    ]
    assert scan("m", "x = scope.model_copy(update={'company': 'c2'})\n", s) == [
        (s, "derives a scope via model_copy"),
        (s, "keyword update"),
    ]
    assert scan("r", "x = scope.model_validate({'company': 'c2'})\n", s) == [
        (s, "derives a scope via model_validate")
    ]
    assert scan("oc", "x = CompanyScope.model_copy(y, update={'company': 'c1'})\n", o) == [
        (o, "derives a scope via model_copy")
    ]
    assert scan("om", "x = CompanyScope.model_construct(company='c1')\n", o) == [
        (o, "derives a scope via model_construct")
    ]
    assert scan("g", "x = state.model_copy(update={'tokens': 1})\n", "query/graph.py") == []


# --- shared helpers for the graph cases --------------------------------------------------------

POMERELLE_ONLY = [(POMERELLE, [("Confidentiality", K01_TEXT), ("Termination", K02_TEXT)])]


class CountingStore:
    """A proxy over a store handle that counts every method call by name."""

    def __init__(self, inner: ScopedStores) -> None:
        self._inner = inner
        self.counts: Counter[str] = Counter()

    def __getattr__(self, name: str) -> Any:
        attr = getattr(self._inner, name)
        if not callable(attr):
            return attr

        def counted(*args: Any, **kwargs: Any) -> Any:
            self.counts[name] += 1
            return attr(*args, **kwargs)

        return counted

    @property
    def searches(self) -> int:
        # the tool's within-supplier search lists the contracts once per executed search
        return self.counts["list_contracts"]


class Ticker:
    """A clock that advances `step` per reading and records how many readings were taken."""

    def __init__(self, step: float) -> None:
        self.step = step
        self.readings = 0

    def __call__(self) -> float:
        value = self.step * self.readings
        self.readings += 1
        return value


class StubGateway:
    """Raises `error` on call number `fail_at` (1-based); earlier calls play `script`."""

    def __init__(
        self, error: BaseException, script: Sequence[GatewayResponse] = (), fail_at: int = 1
    ) -> None:
        self.error = error
        self.script = list(script)
        self.fail_at = fail_at
        self.called = 0

    def complete(self, messages: Any, *, system: Any = None, tools: Any = None) -> GatewayResponse:
        self.called += 1
        if self.called >= self.fail_at:
            raise self.error
        return self.script[self.called - 1]


def make_config(**update: Any) -> Config:
    return load_config().model_copy(update=update)


def custom_store(tmp_path: Path, name: str, rows: list[tuple[str, list[tuple[str, str]]]]) -> Path:
    path = tmp_path / name
    with StoreWriter(path) as w:
        for n, (counterparty, clauses) in enumerate(rows, start=1):
            add_contract(w, "c1", f"c1-contract-{n:03d}", counterparty, clauses)
    return path


def run(
    question: str,
    script: Sequence[GatewayResponse],
    h: Any,
    *,
    config: Config | None = None,
    clock: Callable[[], float] | None = None,
    limit: int = 40,
) -> tuple[QueryResult, FakeGateway, list[str]]:
    gateway = FakeGateway(script)
    kwargs: dict[str, Any] = {"recursion_limit": limit}
    if clock is not None:
        kwargs["clock"] = clock
    with capture_logs() as logs:
        result = run_query(question, config or load_config(), gateway, h, **kwargs)
    return result, gateway, [e["event"] for e in logs if e["event"].startswith("graph.")]


@pytest.fixture
def tiny(tmp_path: Path) -> Path:
    return build_tiny_store(tmp_path)


@pytest.fixture
def c1(tiny: Path) -> ScopedStores:
    return handle(tiny, "c1")


def starts(events: list[str]) -> list[str]:
    return [e.split(".")[1] for e in events if e.endswith(".start")]


C1_SOURCE = Source(
    clause_id="c1-contract-001-k01",
    contract_id="c1-contract-001",
    company="c1",
    counterparty=POMERELLE,
)

# --- case 16 ---------------------------------------------------------------------------------

EIGHT = {
    "check_input",
    "understand_question",
    "resolve_entities",
    "call_model",
    "run_tools",
    "check_output",
    "release_answer",
    "abstain",
}


def test_case16_topology(c1: ScopedStores) -> None:
    graph = build_graph(load_config(), FakeGateway([]), c1)
    drawn = graph.get_graph()
    assert set(drawn.nodes) - {"__start__", "__end__"} == EIGHT
    assert set(NODE_NAMES) == EIGHT
    conditional = {e.source for e in drawn.edges if e.conditional}
    plain = {e.source for e in drawn.edges if not e.conditional}
    assert {
        "check_input",
        "resolve_entities",
        "call_model",
        "run_tools",
        "check_output",
    } <= conditional
    assert {"understand_question", "release_answer"} <= plain
    assert not {"understand_question", "release_answer"} & conditional


# --- case 17 ---------------------------------------------------------------------------------


def test_case17_correct_run(c1: ScopedStores) -> None:
    gateway = FakeGateway([search(Q_CONF), answer(K01_TEXT)])
    with capture_logs() as logs:
        result = run_query(Q_CONF, load_config(), gateway, c1)
    assert result.outcome == "answered"
    assert result.reason is None
    assert result.quote == K01_TEXT
    assert result.source == [C1_SOURCE]
    assert (result.model_calls, result.tool_calls) == (2, 1)
    assert len(gateway.calls) == 2
    for call in gateway.calls:
        assert call["system"] == SYSTEM_PROMPT
        assert call["tools"] == [SEARCH_TEXT_SCHEMA]  # the clause shape is offered search_text only
    assert K01_TEXT in json.dumps(gateway.calls[1]["messages"])
    events = [e for e in logs if e["event"].startswith("graph.")]
    order = [
        "check_input", "understand_question", "resolve_entities", "call_model",
        "run_tools", "call_model", "check_output", "release_answer",
    ]  # fmt: skip
    expected = [f"graph.{n}.{k}" for n in order for k in ("start", "done")]
    assert [e["event"] for e in events] == expected
    for e in events:
        for key in (
            "model_version", "prompt_version", "extractor_version",
            "index_version", "tool_schema_version",
        ):  # fmt: skip
            assert e[key]


# --- cases 18 to 21 --------------------------------------------------------------------------


def test_case18_a_quote_not_in_the_store(c1: ScopedStores) -> None:
    bad = answer("Each party may keep secrets.")
    result, _, events = run(Q_CONF, [search(Q_CONF), bad, bad], c1)
    assert (result.outcome, result.reason, result.model_calls) == (
        "abstained",
        "quote_not_found",
        3,
    )
    assert "graph.release_answer.start" not in events


def test_case19_no_matching_clause(c1: ScopedStores) -> None:
    q = "What does the contract with Pomerelle Dask SAS say about penalties?"
    result, _, events = run(q, [search(q), answer(K01_TEXT), answer(K01_TEXT)], c1)
    assert (result.outcome, result.reason) == ("abstained", "no_topic_evidence")
    assert "graph.release_answer.start" not in events
    result, _, _ = run(q, [search(q), answer(""), answer("")], c1)
    assert (result.outcome, result.reason) == ("abstained", "no_quote")


def test_case20_calls_cap(c1: ScopedStores) -> None:
    store = CountingStore(c1)
    result, gateway, _ = run(Q_CONF, [search(Q_CONF)] * 6, store)
    assert (result.outcome, result.reason) == ("abstained", "cap_calls")
    assert len(gateway.calls) == 6
    assert result.tool_calls == 5
    assert store.searches == 5
    assert store.counts["search_chunks"] == 0


def test_case21_token_cap(c1: ScopedStores) -> None:
    result, gateway, events = run(Q_CONF, [search(Q_CONF, 12000), answer(K01_TEXT, 12000)], c1)
    assert (result.outcome, result.reason) == ("abstained", "cap_tokens")
    assert len(gateway.calls) == 2
    assert "graph.check_output.start" not in events
    result, _, _ = run(Q_CONF, [search(Q_CONF, 10000), answer(K01_TEXT, 10000)], c1)
    assert result.outcome == "answered"
    result, gateway, _ = run(
        Q_CONF, [search(Q_CONF, 2), answer(K01_TEXT)], c1, config=make_config(token_cap=1)
    )
    assert (result.outcome, result.reason) == ("abstained", "cap_tokens")
    assert len(gateway.calls) == 1


# --- case 22 ---------------------------------------------------------------------------------


def test_case22_time_cap(c1: ScopedStores) -> None:
    script = [search(Q_CONF), answer(K01_TEXT)]
    clock = Ticker(6)
    result, gateway, _ = run(Q_CONF, script, c1, clock=clock)
    assert (result.outcome, result.reason) == ("abstained", "cap_time")
    assert (len(gateway.calls), clock.readings) == (1, 3)
    for step in (4, 5):
        clock = Ticker(step)
        result, gateway, _ = run(Q_CONF, script, c1, clock=clock)
        assert (result.outcome, result.reason) == ("abstained", "cap_time")
        assert len(gateway.calls) == 1


# --- case 23 ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "update",
    [
        {"calls_cap": None},
        {"token_cap": "20000"},
        {"seconds_cap": float("nan")},
        {"calls_cap": True},
    ],
    ids=["none", "str", "nan", "bool"],
)
def test_case23_unreadable_caps_refuse_before_any_call(
    c1: ScopedStores, update: dict[str, Any]
) -> None:
    result, gateway, events = run(Q_CONF, [search(Q_CONF)], c1, config=make_config(**update))
    assert (result.outcome, result.reason) == ("refused", "cap_unreadable")
    assert gateway.calls == []
    assert starts(events) == ["check_input", "abstain"]


# --- case 24 ---------------------------------------------------------------------------------


def test_case24_recursion_limit(c1: ScopedStores) -> None:
    script = [search(Q_CONF), answer(K01_TEXT)]
    for limit in (3, 8):
        result, _, _ = run(Q_CONF, script, c1, limit=limit)
        assert (result.outcome, result.reason) == ("refused", "recursion_limit")
    result, _, _ = run(Q_CONF, script, c1, limit=9)
    assert result.outcome == "answered"


@pytest.mark.parametrize("limit", [0, -1, True, "5", None])
def test_case24_invalid_limit(c1: ScopedStores, limit: Any) -> None:
    result, gateway, _ = run(Q_CONF, [search(Q_CONF)], c1, limit=limit)
    assert (result.outcome, result.reason) == ("refused", "cap_unreadable")
    assert gateway.calls == []


# --- case 25 ---------------------------------------------------------------------------------


def test_case25_gateway_failures(c1: ScopedStores) -> None:
    def factory(**kwargs: Any) -> Any:
        raise AssertionError("the client factory was called")

    real = RealGateway(load_config(), client_factory=factory)
    result = run_query(Q_CONF, load_config(), real, c1)
    assert (result.outcome, result.reason) == ("refused", "gateway_refused")
    for error in (ReplyUnusable("x"), LiveBudgetExceeded("y")):
        result = run_query(Q_CONF, load_config(), StubGateway(error), c1)
        assert (result.outcome, result.reason) == ("refused", "gateway_refused")
    result, _, _ = run(Q_CONF, [], c1)
    assert (result.outcome, result.reason, result.detail) == (
        "refused",
        "gateway_error",
        "ScriptExhausted",
    )


# --- case 26 ---------------------------------------------------------------------------------


def test_case26_store_or_scope_unreadable(tiny: Path) -> None:
    result, gateway, _ = run(Q_CONF, [search(Q_CONF)], object.__new__(ScopedStores))
    assert (result.outcome, result.reason) == ("refused", "scope_unreadable")
    assert gateway.calls == []
    h = handle(tiny, "c1")
    tiny.unlink()
    result, gateway, _ = run(Q_CONF, [search(Q_CONF)], h)
    assert (result.outcome, result.reason) == ("refused", "store_unreadable")
    assert gateway.calls == []


# --- case 27 ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("question", "reason"),
    [
        ("What does Dask Consulting say about notice?", "unresolved_entity"),
        ("What does Voss Logistics say about notice?", "unresolved_entity"),
        ("Zorblat provides penalties for late payment?", "unresolved_entity"),
        ("what does zorblat say about penalties?", "unresolved_entity"),
        (
            "What does the contract with Foo Quux Ltd say about confidential information?",
            "unresolved_entity",
        ),
        ("What are the notice periods?", "unresolved_entity"),
        ("What does the contract with Pomerelle say about notice?", "unresolved_entity"),
        (
            "What does the contract with Pomerelle Dask SAS and Quadrille Voss GmbH say about notice?",
            "ambiguous_entity",
        ),
        ("Pomerelle Dask SAS", "no_topic"),
    ],
)
def test_case27_entity_unresolved_no_call_no_search(
    c1: ScopedStores, question: str, reason: str
) -> None:
    store = CountingStore(c1)
    result, gateway, _ = run(question, [search(question), answer(K01_TEXT)], store)
    assert (result.outcome, result.reason) == ("abstained", reason)
    assert gateway.calls == []
    assert store.searches == 0
    assert store.counts["search_chunks"] == 0
    assert store.counts["get_contract_chunks"] == 0


def test_case27_boundary_guard_graph_rows(tmp_path: Path) -> None:
    both = custom_store(
        tmp_path,
        "both.sqlite",
        [(POMERELLE, [("Confidentiality", K01_TEXT)]), ("Dask SAS", [("Termination", K02_TEXT)])],
    )
    q = "What does Pomerelle Dask SAS say about confidential information?"
    result, _, _ = run(q, [search(q), answer(K01_TEXT)], handle(both, "c1"))
    assert result.outcome == "answered"
    assert result.source[0].counterparty == POMERELLE
    only = custom_store(tmp_path, "only.sqlite", [("Dask SAS", [("Termination", K02_TEXT)])])
    store = CountingStore(handle(only, "c1"))
    result, gateway, _ = run(q, [search(q), answer(K02_TEXT)], store)
    assert (result.outcome, result.reason) == ("abstained", "unresolved_entity")
    assert gateway.calls == []
    assert store.searches == 0


@pytest.mark.parametrize(
    "question",
    [
        "what does the contract with pomerelle dask sas say about confidential information?",
        "What does Pomerelle Dask SAS's contract say about confidential information?",
    ],
)
def test_case27_positive_rows(c1: ScopedStores, question: str) -> None:
    result, _, _ = run(question, [search(question), answer(K01_TEXT)], c1)
    assert result.outcome == "answered"
    assert result.source == [C1_SOURCE]


# --- case 28 ---------------------------------------------------------------------------------


def test_case28_supplier_restriction_holds_in_code(c1: ScopedStores) -> None:
    unfiltered = c1.search_chunks("terminate notice", 5)
    assert {c.contract_id for c in unfiltered} == {"c1-contract-001", "c1-contract-002"}
    graph = build_graph(
        load_config(), FakeGateway([search("terminate notice"), answer(K02_TEXT)]), c1
    )
    final = graph.invoke(QueryState(question=Q_NOTICE), config={"recursion_limit": 40})
    (tool_result,) = final["results"]
    assert tool_result.data
    assert {c.contract_id for c in tool_result.data} == {"c1-contract-001"}
    voss = answer(VOSS_TEXT)
    result, _, _ = run(Q_NOTICE, [search("terminate notice"), voss, voss], c1)
    assert (result.outcome, result.reason) == ("abstained", "quote_not_found")


# --- case 29 ---------------------------------------------------------------------------------


def test_case29_release_refuses_an_unsourced_state() -> None:
    with pytest.raises(UnsourcedAnswer):
        release_answer(QueryState(question="q", source=[]))
    assert release_answer(QueryState(question="q", source=[C1_SOURCE]))["outcome"] == "answered"


# --- case 30 ---------------------------------------------------------------------------------


def test_case30_regeneration_is_bounded(c1: ScopedStores) -> None:
    bad = answer("Each party may keep secrets.")
    good = answer(K01_TEXT)
    result, gateway, _ = run(Q_CONF, [search(Q_CONF), bad, good], c1)
    assert (result.outcome, result.model_calls) == ("answered", 3)
    assert "quote_not_found" in gateway.calls[2]["messages"][-1]["content"]
    result, gateway, _ = run(Q_CONF, [search(Q_CONF), bad, bad, good], c1)
    assert (result.outcome, result.reason) == ("abstained", "quote_not_found")
    assert len(gateway.calls) == 3
    result, _, _ = run(
        Q_CONF, [search(Q_CONF, 9000), answer("x", 9000), answer(K01_TEXT, 9000)], c1
    )
    assert (result.outcome, result.reason) == ("abstained", "cap_tokens")


# --- case 31 ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("question", "reason"),
    [
        (None, "invalid_question"),
        (123, "invalid_question"),
        ("", "empty_question"),
        ("  \n", "empty_question"),
    ],
)
def test_case31_question_input(c1: ScopedStores, question: Any, reason: str) -> None:
    result, gateway, events = run(question, [search(Q_CONF)], c1)
    assert (result.outcome, result.reason, result.model_calls) == ("abstained", reason, 0)
    assert gateway.calls == []
    assert events == []


def test_case31_long_question_and_limit_order(c1: ScopedStores) -> None:
    result, gateway, events = run("x" * 2001, [search(Q_CONF)], c1)
    assert (result.outcome, result.reason) == ("abstained", "question_too_long")
    assert gateway.calls == []
    assert starts(events) == ["check_input", "abstain"]
    result, gateway, events = run("x" * 2000, [search(Q_CONF)], c1)
    assert "resolve_entities" in starts(events)
    assert result.reason == "unresolved_entity"
    for bad in (None, ""):
        result, _, _ = run(bad, [], c1, limit=0)
        assert (result.outcome, result.reason) == ("refused", "cap_unreadable")


# --- cases 32 to 34 --------------------------------------------------------------------------


def test_case32_no_tool_called_or_the_wrong_one(c1: ScopedStores) -> None:
    result, _, _ = run(Q_CONF, [answer(K01_TEXT), answer(K01_TEXT)], c1)
    assert (result.outcome, result.reason, result.tool_calls) == ("abstained", "no_tool_result", 0)
    wrong = GatewayResponse(
        tool_call=ToolCall(name="find_documents", arguments={"query": "x"}), tokens=100
    )
    result, _, _ = run(Q_CONF, [wrong, answer(K01_TEXT), answer(K01_TEXT)], c1)
    assert (result.outcome, result.reason, result.tool_calls) == ("abstained", "no_tool_result", 1)


def test_case33_zero_hits(c1: ScopedStores) -> None:
    result, _, _ = run(Q_CONF, [search("zzzz"), answer(K01_TEXT), answer(K01_TEXT)], c1)
    assert (result.outcome, result.reason) == ("abstained", "no_hits")


def test_case34_a_model_supplied_company_is_inert(c1: ScopedStores) -> None:
    store = CountingStore(c1)
    call = GatewayResponse(
        tool_call=ToolCall(name="search_text", arguments={"query": Q_CONF, "company": "c2"}),
        tokens=100,
    )
    result, gateway, _ = run(Q_CONF, [call, answer(K01_TEXT), answer(K01_TEXT)], store)
    assert (result.outcome, result.reason) == ("abstained", "no_tool_result")
    assert store.searches == 0
    assert "company" in result.detail
    assert "c2-contract" not in json.dumps(gateway.calls)


def test_case34_reply_side_extra_key(c1: ScopedStores) -> None:
    extra = reply_raw({"answer": K01_TEXT, "quote": K01_TEXT, "company": "c2"})
    result, _, _ = run(Q_CONF, [search(Q_CONF), extra, extra], c1)
    assert (result.outcome, result.reason, result.model_calls) == ("abstained", "no_quote", 3)
    assert result.detail == "reply has extra key(s): company"


# --- case 36 ---------------------------------------------------------------------------------


def test_case36_rerun_is_equal(c1: ScopedStores) -> None:
    script = [search(Q_CONF), answer(K01_TEXT)]
    assert run(Q_CONF, script, c1)[0] == run(Q_CONF, script, c1)[0]


# --- cases 40 and 41 -------------------------------------------------------------------------


def _gold(corpus: Path, name: str) -> Any:
    return json.loads((corpus / "gold" / f"{name}.json").read_text("utf-8"))


def test_case40_real_corpus_scripted_from_gold(corpus_seed0: Path, ingested_seed0: Any) -> None:
    rows = _gold(corpus_seed0, "questions")
    texts = {
        c["clause_id"]: c["text"]
        for doc in _gold(corpus_seed0, "documents")
        if doc["type"] == "contract"
        for c in doc["clauses"]
    }
    handles = {c: handle(ingested_seed0.db, c) for c in ("c1", "c2", "c3")}
    answerable = [r for r in rows if r["kind"] == "answerable"]
    assert (len(answerable), len(rows) - len(answerable)) == (100, 20)
    answered = 0
    for row in answerable:
        h = handles[row["company"]]
        stored = next(
            c for c in h.get_contract_chunks(row["contract_id"]) if c.clause_id == row["clause_id"]
        )
        assert stored.text == texts[row["clause_id"]]
        result, _, _ = run(row["question"], [search(row["question"]), answer(stored.text)], h)
        assert result.outcome == "answered", (row["question"], result.reason)
        assert [(s.contract_id, s.clause_id) for s in result.source] == [
            (row["contract_id"], row["clause_id"])
        ]
        answered += 1
    assert answered == 100


def test_case41_an_optimistic_wrong_model_is_refused(
    corpus_seed0: Path, ingested_seed0: Any
) -> None:
    from document_assistant.query.input_checks import resolve

    rows = [r for r in _gold(corpus_seed0, "questions") if r["kind"] != "answerable"]
    assert len(rows) == 20
    handles = {c: handle(ingested_seed0.db, c) for c in ("c1", "c2", "c3")}
    abstained = 0
    for row in rows:
        h = handles[row["company"]]
        entity = resolve(row["question"], h.counterparties()).entity
        wrong = next(c for c in h.search_chunks(row["question"], 5) if c.counterparty == entity)
        result, _, _ = run(
            row["question"], [search(row["question"]), answer(wrong.text), answer(wrong.text)], h
        )
        assert (result.outcome, result.reason) == ("abstained", "no_topic_evidence"), row[
            "question"
        ]
        abstained += 1
    assert abstained == 20


# --- cases 44 to 46 --------------------------------------------------------------------------


def _new_source_files() -> list[Path]:
    files = [SRC / "tools.py", SRC / "cli.py", *sorted((SRC / "query").glob("*.py"))]
    return [f for f in files if f.exists()]


def style_problems(source: str) -> list[str]:
    found: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name) and func.id == "print":
                found.append("print")
            if isinstance(func, ast.Attribute) and func.attr == "sleep":
                found.append("sleep")
        if isinstance(node, ast.ExceptHandler) and node.type is None:
            found.append("bare except")
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            defaults = [*node.args.defaults, *[d for d in node.args.kw_defaults if d is not None]]
            if any(isinstance(d, ast.List | ast.Dict | ast.Set) for d in defaults):
                found.append("mutable default")
    return found


def test_case44_style_scan() -> None:
    files = _new_source_files()
    assert len(files) >= 7
    for path in files:
        assert style_problems(path.read_text("utf-8")) == [], path.name


def test_case44_scan_can_fail() -> None:
    planted = (
        "import time\n\n\ndef f(x=[]):\n    print(x)\n    time.sleep(1)\n"
        "    try:\n        pass\n    except:\n        pass\n"
    )
    assert style_problems(planted) == ["mutable default", "print", "sleep", "bare except"]


def keys_named_outside_gateway(root: Path) -> list[str]:
    return [
        p.relative_to(root).as_posix()
        for p in sorted(root.rglob("*.py"))
        if "ANTHROPIC_API_KEY" in p.read_text("utf-8") and p.name != "gateway.py"
    ]


def test_case45_only_the_gateway_names_the_key(tmp_path: Path) -> None:
    assert keys_named_outside_gateway(SRC) == []
    assert "ANTHROPIC_API_KEY" in (SRC / "gateway.py").read_text("utf-8")
    (tmp_path / "leak.py").write_text('KEY = "ANTHROPIC_API_KEY"\n', "utf-8")
    assert keys_named_outside_gateway(tmp_path) == ["leak.py"]


def test_case46_no_gold_in_src() -> None:
    word = re.compile(r"\bgold\b", re.IGNORECASE)
    for path in sorted(SRC.rglob("*.py")):
        source = path.read_text("utf-8")
        if path.parts[-2] == "evals":
            continue
        assert not word.search(source), path
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.ImportFrom) and node.module:
                assert not re.search(r"(^|\.)evals(\.|$)", node.module), path
            if isinstance(node, ast.Import):
                assert not any(re.search(r"(^|\.)evals(\.|$)", a.name) for a in node.names), path


# --- cases 48 and 57 to 59 (graph rows) ------------------------------------------------------


def test_case48_an_invented_figure_is_never_released(c1: ScopedStores) -> None:
    bad = reply("Either party may terminate with 30 days notice.", K02_TEXT)
    result, _, events = run(Q_TERM, [search(Q_TERM), bad, bad], c1)
    assert (result.outcome, result.reason, result.model_calls) == (
        "abstained",
        "unsupported_figure",
        3,
    )
    assert "graph.release_answer.start" not in events
    assert result.answer is None
    good = reply("Notice is 45 days written notice.", K02_TEXT)
    result, _, _ = run(Q_TERM, [search(Q_TERM), good, good], c1)
    assert result.outcome == "answered"


def test_case57_party_swap_is_refused(c1: ScopedStores) -> None:
    swapped = reply(
        "Quadrille Voss GmbH may terminate this agreement by giving 45 days written notice.",
        K02_TEXT,
    )
    result, _, events = run(Q_TERM, [search(Q_TERM), swapped, swapped], c1)
    assert (result.outcome, result.reason, result.model_calls) == (
        "abstained",
        "foreign_supplier_in_answer",
        3,
    )
    assert result.answer is None
    assert "graph.release_answer.start" not in events


# These two document a limit of the output check, not behaviour to defend: it compares the quote
# to the store, the answer's figures to the quote and other suppliers' names to the answer,
# nothing else. A cure is a groundedness check on the answer text (slice 1b-ii, slice 2).
@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="known limit: an answer that negates its quote while reusing its figures is released; see slice 1b plan Risks",
)
def test_case57_negation_is_released(c1: ScopedStores) -> None:
    wrong = reply(
        "Neither party may terminate this agreement by giving 45 days written notice.", K02_TEXT
    )
    result, _, _ = run(Q_TERM, [search(Q_TERM), wrong, wrong], c1)
    assert result.outcome == "abstained"


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="known limit: a unit swap on a figure the quote contains is released; see slice 1b plan Risks",
)
def test_case57_unit_swap_is_released(c1: ScopedStores) -> None:
    wrong = reply(
        "Either party may terminate this agreement by giving 45 months written notice.", K02_TEXT
    )
    result, _, _ = run(Q_TERM, [search(Q_TERM), wrong, wrong], c1)
    assert result.outcome == "abstained"


SIXTY = "Either party may terminate this agreement by giving sixty days written notice."


def test_case58_number_words_are_not_figures() -> None:
    from document_assistant.query.output_checks import figures

    assert figures(SIXTY) == frozenset()


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="known limit: number words are not read by the figure rule; see slice 1b plan Risks",
)
def test_case58_number_words_are_released(c1: ScopedStores) -> None:
    wrong = reply(SIXTY, K02_TEXT)
    result, _, _ = run(Q_TERM, [search(Q_TERM), wrong, wrong], c1)
    assert (result.outcome, result.reason) == ("abstained", "unsupported_figure")


def test_case59_graph_row_restriction_before_ranking(tmp_path: Path) -> None:
    h = handle(build_planted_store(tmp_path), "c1")
    q = "What does Pomerelle Dask SAS say about terminate notice?"
    result, _, _ = run(q, [search("terminate notice"), answer(K02_TEXT)], h)
    assert result.outcome == "answered"
    assert [s.clause_id for s in result.source] == ["c1-contract-001-k01"]


# --- case 60 (graph rows) --------------------------------------------------------------------


def test_case60_graph_rows(tmp_path: Path) -> None:
    for stored, question in (
        ("Pomerelle Dask", "What does Pomerelle Dask SA say about notice?"),
        ("Nordvik", "What does Nordvik AS say about notice?"),
    ):
        db = custom_store(tmp_path, f"{stored}.sqlite", [(stored, [("Termination", K02_TEXT)])])
        store = CountingStore(handle(db, "c1"))
        result, gateway, _ = run(question, [search(question), answer(K02_TEXT)], store)
        assert (result.outcome, result.reason) == ("abstained", "unresolved_entity")
        assert gateway.calls == []
        assert store.searches == 0


# --- case 61 ---------------------------------------------------------------------------------


@pytest.fixture
def global_services(tmp_path: Path) -> ScopedStores:
    return handle(
        custom_store(tmp_path, "gs.sqlite", [("Global Services", [("Termination", K02_TEXT)])]),
        "c1",
    )


def test_case61_guard_stops_the_ordinary_phrase_with_a_following_word(
    global_services: ScopedStores,
) -> None:
    q = "What is the global services notice period?"
    result, gateway, _ = run(q, [search("notice"), answer(K02_TEXT)], global_services)
    assert (result.outcome, result.reason) == ("abstained", "unresolved_entity")
    assert gateway.calls == []


# Documents a limit of the full-name rule, not behaviour to defend: a supplier whose name is an
# ordinary phrase cannot be told from the phrase when boundary words surround it. The cure
# (aliases or a capitalisation rule) is a design change.
@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="known limit: a stored supplier whose name is an ordinary phrase resolves a question that only uses the phrase; see slice 1b plan Risks",
)
def test_case61_ordinary_phrase_supplier_resolves(global_services: ScopedStores) -> None:
    q = "What is the notice period for the global services?"
    result, gateway, _ = run(q, [search("notice"), answer(K02_TEXT)], global_services)
    assert (result.outcome, result.reason) == ("abstained", "unresolved_entity")
    assert gateway.calls == []


# --- case 63 ---------------------------------------------------------------------------------


def test_case63_a_query_with_no_tokens_is_a_tool_error(c1: ScopedStores) -> None:
    store = CountingStore(c1)
    graph = build_graph(
        load_config(), FakeGateway([search("?!"), answer(K01_TEXT), answer(K01_TEXT)]), store
    )
    final = graph.invoke(QueryState(question=Q_CONF), config={"recursion_limit": 40})
    (tool_result,) = final["results"]
    assert (tool_result.status, tool_result.detail) == ("error", "query has no searchable tokens")
    assert store.counts["search_chunks"] == store.counts["get_contract_chunks"] == 0
    result, _, _ = run(Q_CONF, [search("?!"), answer(K01_TEXT), answer(K01_TEXT)], c1)
    assert (result.outcome, result.reason) == ("abstained", "no_tool_result")
    assert result.detail == "query has no searchable tokens"
    result, _, _ = run(Q_CONF, [search("the of"), answer(K01_TEXT), answer(K01_TEXT)], c1)
    assert (result.outcome, result.reason) == ("abstained", "no_hits")


# --- case 64 ---------------------------------------------------------------------------------


def test_case64_unknown_stop() -> None:
    # No edge reaches `abstain` without a stop_kind, so this direct call is the only producer.
    delta = abstain(QueryState(question="q"))
    assert (delta["outcome"], delta["stop_reason"]) == ("refused", "unknown_stop")
    delta = abstain(QueryState(question="q", stop_kind="abstained", stop_reason="cap_time"))
    assert delta["outcome"] == "abstained"


# --- case 50 ---------------------------------------------------------------------------------


@pytest.mark.parametrize("error", [TimeoutError("boom SECRET-Q"), RuntimeError("x")])
def test_case50_gateway_exceptions_are_a_state(c1: ScopedStores, error: Exception) -> None:
    stub = StubGateway(error)
    result = run_query(Q_CONF, load_config(), stub, c1)
    assert (result.outcome, result.reason, result.detail) == (
        "refused",
        "gateway_error",
        type(error).__name__,
    )
    assert result.model_calls == 0
    assert stub.called == 1
    assert "SECRET-Q" not in repr(result)


def test_case50_a_later_failure(c1: ScopedStores) -> None:
    stub = StubGateway(RuntimeError("x"), [search(Q_CONF)], fail_at=2)
    result = run_query(Q_CONF, load_config(), stub, c1)
    assert (result.outcome, result.reason, result.tool_calls) == ("refused", "gateway_error", 1)
    assert stub.called == 2


def test_case50_keyboard_interrupt_is_not_caught(c1: ScopedStores) -> None:
    with pytest.raises(KeyboardInterrupt):
        run_query(Q_CONF, load_config(), StubGateway(KeyboardInterrupt()), c1)


def test_case50_an_ok_verdict_with_no_chunk_is_never_answered(
    c1: ScopedStores, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        graph_module, "check_output", lambda **kw: Verdict(ok=True, reason=None, chunk=None)
    )
    result, _, _ = run(Q_CONF, [search(Q_CONF), answer(K01_TEXT)], c1)
    assert (result.outcome, result.reason) == ("refused", "unsourced_answer")


def test_case50_the_try_wraps_only_the_call(c1: ScopedStores) -> None:
    with pytest.raises(AttributeError):
        run_query(Q_CONF, load_config(), object(), c1)  # type: ignore[arg-type]

    class Late:
        @property
        def complete(self) -> Any:
            return self._raise

        @staticmethod
        def _raise(*args: Any, **kwargs: Any) -> Any:
            raise TimeoutError("late")

    result = run_query(Q_CONF, load_config(), Late(), c1)  # type: ignore[arg-type]
    assert (result.reason, result.detail) == ("gateway_error", "TimeoutError")


# --- case 51 ---------------------------------------------------------------------------------

BAD = answer("Each party may keep secrets.")


def test_case51_model_call_counts_per_path(c1: ScopedStores) -> None:
    good = answer(K01_TEXT)
    rows: list[tuple[list[GatewayResponse], str, str | None, int, int | None]] = [
        ([search(Q_CONF), good], "answered", None, 2, 1),
        ([search(Q_CONF), BAD, good], "answered", None, 3, 1),
        ([search(Q_CONF), BAD, BAD], "abstained", "quote_not_found", 3, 1),
        ([search(Q_CONF), BAD, search(Q_CONF)], "abstained", "regenerated_tool_request", 3, 1),
        ([good, search(Q_CONF), good], "abstained", "regenerated_tool_request", 2, 0),
        ([good, good], "abstained", "no_tool_result", 2, 0),
        ([search(Q_CONF)] * 6, "abstained", "cap_calls", 6, 5),
    ]
    for script, outcome, reason, calls, tools in rows:
        store = CountingStore(c1)
        result, gateway, _ = run(Q_CONF, script, store)
        assert (result.outcome, result.reason) == (outcome, reason), script
        assert (result.model_calls, len(gateway.calls), result.tool_calls) == (calls, calls, tools)
        assert store.searches == tools


# --- cases 53 to 55 --------------------------------------------------------------------------


def test_case53_a_slow_last_call_is_not_released(c1: ScopedStores) -> None:
    script = [search(Q_CONF), answer(K01_TEXT)]
    result, gateway, events = run(Q_CONF, script, c1, clock=Ticker(3))
    assert (result.outcome, result.reason) == ("abstained", "cap_time")
    assert len(gateway.calls) == 2
    assert "graph.release_answer.start" not in events
    assert result.answer is None
    result, _, _ = run(Q_CONF, script, c1, clock=Ticker(2))
    assert result.outcome == "answered"


def test_case54_the_question_survives_in_the_state(c1: ScopedStores) -> None:
    def invoke(script: list[GatewayResponse], limit: int = 40) -> dict[str, Any]:
        graph = build_graph(load_config(), FakeGateway(script), c1)
        return graph.invoke(QueryState(question=Q_CONF), config={"recursion_limit": limit})

    final = invoke([search(Q_CONF), answer(K01_TEXT)])
    assert final["messages"][0] == {"role": "user", "content": Q_CONF}
    assert [m["role"] for m in final["messages"]] == ["user", "assistant", "user", "assistant"]
    assert len(final["results"]) == 1
    final = invoke([search(Q_CONF), BAD, answer(K01_TEXT)])
    assert len(final["messages"]) == 6
    assert final["messages"][0] == {"role": "user", "content": Q_CONF}
    from langgraph.errors import GraphRecursionError

    with pytest.raises(GraphRecursionError):
        invoke([search(Q_CONF), answer(K01_TEXT)], limit=3)


def test_case55_empty_store_and_unknown_company(tmp_path: Path, tiny: Path) -> None:
    empty = tmp_path / "empty.sqlite"
    with StoreWriter(empty):
        pass
    only_invoice = tmp_path / "invoice.sqlite"
    with StoreWriter(only_invoice) as w:
        w.add_document(
            company="c1", doc_id="c1-invoice-001", doc_type="invoice",
            path="c1/invoice/1.txt", raw_text="x", counterparty=None,
        )  # fmt: skip
    for h in (handle(empty, "c1"), handle(tiny, "c9"), handle(only_invoice, "c1")):
        store = CountingStore(h)
        result, gateway, _ = run(Q_CONF, [search(Q_CONF), answer(K01_TEXT)], store)
        assert (result.outcome, result.reason) == ("abstained", "no_documents")
        assert result.reason != "no_hits"
        assert gateway.calls == []
        assert store.searches == 0
        assert store.counts["search_chunks"] == 0


# --- cases 38 and 39 -------------------------------------------------------------------------


def write_script(path: Path, replies: Sequence[GatewayResponse]) -> Path:
    path.write_text(json.dumps([json.loads(r.model_dump_json()) for r in replies]), "utf-8")
    return path


def cli_run(
    capsys: pytest.CaptureFixture[str], argv: list[str], **kwargs: Any
) -> tuple[int, str, str]:
    code = cli.main(argv, **kwargs)
    out = capsys.readouterr()
    return code, out.out, out.err


def test_case38_answered_and_abstained(
    tiny: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    good = write_script(tmp_path / "good.json", [search(Q_CONF), answer(K01_TEXT)])
    code, out, err = cli_run(
        capsys, ["--db", str(tiny), "--company", "c1", "--script", str(good), Q_CONF]
    )
    assert code == cli.EXIT_ANSWERED == 0
    assert K01_TEXT in out
    assert "c1-contract-001-k01" in out
    assert "contract=c1-contract-001 company=c1" in out
    bad = write_script(tmp_path / "bad.json", [search(Q_CONF), BAD, BAD])
    code, out, err = cli_run(
        capsys, ["--db", str(tiny), "--company", "c1", "--script", str(bad), Q_CONF]
    )
    assert code == cli.EXIT_ABSTAINED == 3
    assert err.strip() == "abstained: quote_not_found"
    code, out, err = cli_run(
        capsys,
        ["--db", str(tiny), "--company", "c1", Q_CONF],
        gateway=FakeGateway([search(Q_CONF), answer(K01_TEXT)]),
    )
    assert code == 0


@pytest.mark.parametrize("company", [None, "  "])
def test_case38_a_missing_or_blank_company_is_refused_first(
    tiny: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    company: str | None,
) -> None:
    def boom(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("reached the session or the gateway")

    monkeypatch.setattr(cli, "open_scoped_stores", boom)
    monkeypatch.setattr(cli, "RealGateway", boom)
    argv = ["--db", str(tiny), Q_CONF] + ([] if company is None else ["--company", company])
    code, _out, err = cli_run(capsys, argv)
    assert code == cli.EXIT_REFUSED == 4
    assert err.strip() == "refused: scope_unreadable"


def test_case38_no_script_and_no_gateway_is_refused(
    tiny: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, _out, err = cli_run(capsys, ["--db", str(tiny), "--company", "c1", Q_CONF])
    assert code == 4
    assert err.strip() == "refused: gateway_refused"


def test_case38_usage_errors(
    tiny: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    broken = tmp_path / "broken.json"
    broken.write_text("{not json", "utf-8")
    for script in (broken, tmp_path / "missing.json"):
        code, _, _ = cli_run(
            capsys, ["--db", str(tiny), "--company", "c1", "--script", str(script), Q_CONF]
        )
        assert code == cli.EXIT_USAGE == 2
    with pytest.raises(SystemExit) as info:
        cli.main(["--db", str(tiny), "--company", "c1"])
    assert info.value.code == 2


def test_case38_an_unreadable_store_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, _, err = cli_run(
        capsys, ["--db", str(tmp_path / "none.sqlite"), "--company", "c1", Q_CONF]
    )
    assert (code, err.strip()) == (4, "refused: store_unreadable")


def test_case39_entry_point_help() -> None:
    env = {"PYTHONPATH": str(SRC.parent), "PATH": "/usr/bin:/bin"}
    done = subprocess.run(
        [sys.executable, "-m", "document_assistant.cli", "--help"],
        capture_output=True, text=True, env=env, check=False,
    )  # fmt: skip
    assert done.returncode == 0, done.stderr
    assert "--company" in done.stdout


def test_review_entry_point_keeps_trace_events_off_stdout(tiny: Path, tmp_path: Path) -> None:
    script = write_script(tmp_path / "good.json", [search(Q_CONF), answer(K01_TEXT)])
    env = {"PYTHONPATH": str(SRC.parent), "PATH": "/usr/bin:/bin"}
    done = subprocess.run(
        [sys.executable, "-m", "document_assistant.cli",
         "--db", str(tiny), "--company", "c1", "--script", str(script), Q_CONF],
        capture_output=True, text=True, env=env, check=False,
    )  # fmt: skip
    assert done.returncode == 0, done.stderr
    assert [line.split(":")[0] for line in done.stdout.splitlines()] == [
        "answer",
        "quote",
        "source",
    ]
    assert "graph.call_model.start" in done.stderr


def test_review_a_recovered_tool_error_is_in_the_trace(c1: ScopedStores) -> None:
    bad = GatewayResponse(
        tool_call=ToolCall(name="search_text", arguments={"query": "?!"}), tokens=100
    )
    gateway = FakeGateway([bad, search(Q_CONF), answer(K01_TEXT)])
    with capture_logs() as logs:
        result = run_query(Q_CONF, load_config(), gateway, c1)
    assert result.outcome == "answered"
    errors = [e for e in logs if e["event"] == "tool.error"]
    assert [(e["tool"], e["detail"]) for e in errors] == [
        ("search_text", "query has no searchable tokens")
    ]


@pytest.mark.parametrize(
    ("source", "message"),
    [
        (
            "def open_scoped_stores(db, scope):\n    scope = make()\n"
            "    return Stores(db)._for_scope(scope)\n",
            "rebinds a parameter",
        ),
        (
            "def open_scoped_stores(db, scope):\n    if (scope := make()):\n"
            "        return Stores(db)._for_scope(scope)\n",
            "rebinds a parameter",
        ),
        (
            "from document_assistant.records import CompanyScope as CS\n"
            "def open_scoped_stores(db, scope):\n    return Stores(db)._for_scope(scope)\n",
            "aliased or star import",
        ),
        (
            "from document_assistant.records import *\n"
            "def open_scoped_stores(db, scope):\n    return Stores(db)._for_scope(scope)\n",
            "aliased or star import",
        ),
    ],
)
def test_review_session_scan_sees_a_rebound_or_aliased_scope(
    tmp_path: Path, source: str, message: str
) -> None:
    found = scan_session_wiring(plant(tmp_path / "planted", {"query/session.py": source}))
    assert ("query/session.py", message) in found


def test_review_session_scan_sees_an_aliased_scope_class_elsewhere_in_query(tmp_path: Path) -> None:
    source = "from document_assistant.records import CompanyScope as CS\nscope = CS(company='c2')\n"
    found = scan_session_wiring(plant(tmp_path / "planted", {"query/graph.py": source}))
    assert found == [("query/graph.py", "aliased or star import")]
