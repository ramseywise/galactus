"""Slice 1a-iii: the read handle and the tenancy rules (cases 25 to 38, 40 to 42, 44, 45, 49)."""

from __future__ import annotations

import ast
import hashlib
import importlib.util
import inspect
import json
import re
import sqlite3
import tomllib
import types
import unicodedata
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from document_assistant import stores
from document_assistant.records import CompanyScope
from document_assistant.stores import (
    STOPWORDS,
    STOPWORDS_EN,
    STOPWORDS_FR,
    STOPWORDS_LEGAL,
    ScopedStores,
    ScopeUnreadable,
    Stores,
    StoreUnreadable,
    StoreWriter,
    _scoped_stores,
)
from pydantic import ValidationError

pytest_plugins = ["da_shared_fixtures"]
pytestmark = pytest.mark.usefixtures("_offline")

DA_ROOT = Path(__file__).resolve().parents[1]
REPO = DA_ROOT.parents[2]
PKG = DA_ROOT / "src" / "document_assistant"
COMPANIES = ("c1", "c2", "c3")

# --- shared helpers --------------------------------------------------------------------------


def own_tokens(text: str) -> list[str]:
    """The test's own tokeniser (NFC, casefold, letters and digits), not imported from stores."""
    return re.findall(r"[^\W_]+", unicodedata.normalize("NFC", text).casefold())


def own_match(query_tokens: list[str], chunk_tokens: set[str], stop: frozenset[str]) -> bool:
    """The plan's match rule written out again: equal, or a prefix when the query token is 5+."""
    for t in query_tokens:
        if t in stop:
            continue
        if any(c == t or (len(t) >= 5 and c.startswith(t)) for c in chunk_tokens):
            return True
    return False


def handle_for(db: Path, company: str) -> ScopedStores:
    return Stores(db)._for_scope(CompanyScope(company=company))


def gold(corpus: Path, name: str) -> Any:
    return json.loads((corpus / "gold" / f"{name}.json").read_text("utf-8"))


@pytest.fixture(scope="module")
def db0(ingested_seed0: Any) -> Path:
    return ingested_seed0.db


@pytest.fixture(scope="module")
def tenancy0(corpus_seed0: Path) -> dict[str, Any]:
    return gold(corpus_seed0, "tenancy")  # type: ignore[no-any-return]


def contract_records(corpus: Path, company: str) -> list[dict[str, Any]]:
    return [
        r for r in gold(corpus, "documents") if r["company"] == company and r["type"] == "contract"
    ]


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def small_db(path: Path, spec: list[tuple[str, str, str, list[tuple[str, str, str]]]]) -> Path:
    """spec: (company, doc_id, counterparty, [(clause_id, title, text)])."""
    with StoreWriter(path) as w:
        for company, doc_id, cp, clauses in spec:
            w.add_document(
                company=company,
                doc_id=doc_id,
                doc_type="contract",
                path=f"{company}/contract/{doc_id}.txt",
                raw_text="x",
                counterparty=cp,
            )
            for i, (clause_id, title, text) in enumerate(clauses, start=1):
                w.add_chunk(
                    company=company,
                    doc_id=doc_id,
                    clause_id=clause_id,
                    ordinal=i,
                    counterparty=cp,
                    title=title,
                    text=text,
                )
    return path


# --- case 25 ---------------------------------------------------------------------------------

ARG_FACTORIES: dict[str, Callable[[str, dict[str, Any]], dict[str, Any]]] = {
    "search_chunks": lambda company, entry: {"query": entry["query"], "k": entry["k"]},
    "get_contract_chunks": lambda company, entry: {"contract_id": entry["contract_id"]},
    "list_contracts": lambda company, entry: {},
    "counterparties": lambda company, entry: {},
    "count_documents": lambda company, entry: {},
    "count_chunks": lambda company, entry: {},
    "find_documents": lambda company, entry: {
        "doc_type": "invoice",
        "date_from": "2024-01-01",
        "date_to": "2024-12-31",
    },
    "get_fields": lambda company, entry: {"doc_ids": [], "names": []},
    "get_workbooks": lambda company, entry: {},
}
# Slice 2 methods have no entry in gold `tenancy.json`; `test_da_fields_scoped.py` covers them.
GOLD_METHODS = [
    n for n in ARG_FACTORIES if n not in ("find_documents", "get_fields", "get_workbooks")
]


def public_methods(cls: type) -> set[str]:
    return {name for name, _ in inspect.getmembers(cls) if not name.startswith("_")}


def check_surface(cls: type) -> list[str]:
    """Differences between the public surface of `cls` and ARG_FACTORIES, as messages."""
    methods, keys = public_methods(cls), set(ARG_FACTORIES)
    problems = [
        f"public method without an ARG_FACTORIES entry: {n}" for n in sorted(methods - keys)
    ]
    problems += [f"ARG_FACTORIES key without a method: {n}" for n in sorted(keys - methods)]
    return problems


def test_case25_surface_is_exactly_nine() -> None:
    assert public_methods(ScopedStores) == {
        "search_chunks",
        "get_contract_chunks",
        "list_contracts",
        "counterparties",
        "count_documents",
        "count_chunks",
        "find_documents",
        "get_fields",
        "get_workbooks",
    }
    assert check_surface(ScopedStores) == []


def test_case25_check_surface_can_fail() -> None:
    class Seven(ScopedStores):
        def delete_everything(self) -> None: ...

    class Five:
        def search_chunks(self) -> None: ...

    problems = check_surface(Seven)
    assert problems == ["public method without an ARG_FACTORIES entry: delete_everything"]
    assert len(check_surface(Five)) == 8


def test_case25_signatures() -> None:
    forbidden = {"company", "tenant", "scope"}
    want = {
        "search_chunks": ["query", "k"],
        "get_contract_chunks": ["contract_id"],
        "list_contracts": [],
        "counterparties": [],
        "count_documents": [],
        "count_chunks": [],
        "find_documents": ["doc_type", "date_from", "date_to"],
        "get_fields": ["doc_ids", "names"],
        "get_workbooks": [],
    }
    for name, params in want.items():
        got = [p for p in inspect.signature(getattr(ScopedStores, name)).parameters if p != "self"]
        assert got == params, name
        assert not forbidden & set(got)


# --- case 26 ---------------------------------------------------------------------------------

BAD_SCOPES: dict[str, Any] = {
    "none": None,
    "string": "c1",
    "namespace": types.SimpleNamespace(company="c1"),
    "blank": CompanyScope.model_construct(company=""),
    "spaces": CompanyScope.model_construct(company="   "),
    "padded": CompanyScope.model_construct(company=" c1 "),
}


def _tenancy_entry_for_args() -> dict[str, Any]:
    return {"query": "terminate", "k": 3, "contract_id": "c1-contract-001"}


@pytest.mark.parametrize("name", list(BAD_SCOPES))
def test_case26_bad_scope_raises(name: str, db0: Path) -> None:
    scope = BAD_SCOPES[name]
    with pytest.raises(ScopeUnreadable):
        Stores(db0)._for_scope(scope)
    with pytest.raises(ScopeUnreadable):
        _scoped_stores(db0, scope)


def test_case26_every_method_on_an_unbuilt_handle_raises() -> None:
    entry = _tenancy_entry_for_args()
    for handle in (object.__new__(ScopedStores), ScopedStores()):
        for name, factory in ARG_FACTORIES.items():
            with pytest.raises(ScopeUnreadable):
                getattr(handle, name)(**factory("c1", entry))


def test_case26_no_way_to_name_a_handle(db0: Path) -> None:
    with pytest.raises(ValidationError):
        CompanyScope()  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        ScopedStores(db0, CompanyScope(company="c1"))  # type: ignore[call-arg]


def test_case26_scope_checked_before_the_db_is_read(tmp_path: Path) -> None:
    db = small_db(
        tmp_path / "s.sqlite", [("c1", "c1-contract-001", "Alpha Co", [("k1", "T", "x")])]
    )
    stores_ = Stores(db)
    db.unlink()
    with pytest.raises(ScopeUnreadable):
        stores_._for_scope(None)  # type: ignore[arg-type]
    with pytest.raises(StoreUnreadable):
        stores_._for_scope(CompanyScope(company="c1"))


# --- case 27 ---------------------------------------------------------------------------------


def project(handle: ScopedStores, name: str, entry: Any, company: str) -> Any:
    kwargs = ARG_FACTORIES[name](company, entry if isinstance(entry, dict) else {})
    result = getattr(handle, name)(**kwargs)
    if name == "search_chunks":
        return sorted(c.clause_id for c in result)
    if name == "get_contract_chunks":
        return [c.clause_id for c in result]
    if name == "counterparties":
        return sorted(result)
    return result


def expected(entry: dict[str, Any], name: str) -> Any:
    value = entry[name]
    if name in ("search_chunks", "get_contract_chunks"):
        return sorted(value["clause_ids"]) if name == "search_chunks" else value["clause_ids"]
    if name == "counterparties":
        return sorted(value)
    return value


@pytest.mark.parametrize("company", COMPANIES)
def test_case27_gold_equality(company: str, db0: Path, tenancy0: dict[str, Any]) -> None:
    handle = handle_for(db0, company)
    entry = tenancy0[company]
    for name in GOLD_METHODS:
        sub = entry[name] if isinstance(entry[name], dict) else {}
        got = project(handle, name, sub, company)
        assert got == expected(entry, name), (company, name)
    assert len(entry["search_chunks"]["clause_ids"]) == 3
    assert len(handle.search_chunks("terminate", 3)) == 3
    assert len(entry["list_contracts"]) == 15 and len(entry["counterparties"]) == 15
    assert entry["count_documents"] == 100
    assert handle.count_chunks() == entry["count_chunks"] > 0
    assert entry["get_contract_chunks"]["clause_ids"]


# --- case 28 ---------------------------------------------------------------------------------


@pytest.mark.parametrize("company", COMPANIES)
def test_case28_terminate_premise(
    company: str, corpus_seed0: Path, tenancy0: dict[str, Any]
) -> None:
    hits: list[str] = []
    for rec in contract_records(corpus_seed0, company):
        rendered = (corpus_seed0 / rec["path"]).read_text("utf-8")
        for clause in rec["clauses"]:
            assert clause["text"] in rendered and clause["title"] in rendered
            tokens = own_tokens(f"{rec['counterparty']} {clause['title']} {clause['text']}")
            if any(t.startswith("terminate") for t in tokens):
                hits.append(clause["clause_id"])
    assert sorted(hits) == sorted(tenancy0[company]["search_chunks"]["clause_ids"])
    assert len(hits) == 3


# --- case 29 ---------------------------------------------------------------------------------


@pytest.mark.parametrize("company", COMPANIES)
def test_case29_no_leak(
    company: str, db0: Path, corpus_seed0: Path, tenancy0: dict[str, Any]
) -> None:
    handle = handle_for(db0, company)
    others = [c for c in COMPANIES if c != company]
    foreign_cp = contract_records(corpus_seed0, others[0])[0]["counterparty"]
    own_cp = contract_records(corpus_seed0, company)[0]["counterparty"]
    queries = {
        "terminate": 3,
        "payment": None,
        "foreign": foreign_cp,
        "question": f"What does the contract with {own_cp} say about payment terms?",
    }
    for label, query in (
        ("terminate", "terminate"),
        ("payment", "payment"),
        ("foreign", foreign_cp),
        ("question", queries["question"]),
    ):
        result = handle.search_chunks(str(query), 50)
        if label != "foreign":  # the foreign counterparty may legitimately match nothing here
            assert result, label
        for chunk in result:
            assert chunk.company == company and chunk.clause_id.startswith(f"{company}-")
    assert len(handle.search_chunks("terminate", 50)) == 3
    own001 = handle.get_contract_chunks(f"{company}-contract-001")
    assert own001 and all(c.company == company for c in own001)
    foreign001 = f"{others[0]}-contract-001"
    assert handle.get_contract_chunks(foreign001) == []
    assert handle.get_contract_chunks("no-such-contract") == []
    ids = handle.list_contracts()
    assert len(ids) == 15 and all(i.startswith(f"{company}-") for i in ids)
    assert handle.count_documents() == tenancy0[company]["count_documents"] == 100
    assert handle.count_chunks() == tenancy0[company]["count_chunks"]


# --- case 30 ---------------------------------------------------------------------------------


def test_case30_aggregates_follow_their_own_company(
    db0: Path,
    ingested_perturbed: Any,
    corpus_seed0: Path,
    corpus_perturbed_c2: Path,
    tenancy0: dict[str, Any],
) -> None:
    perturbed_db = ingested_perturbed.db
    tenancy_p = gold(corpus_perturbed_c2, "tenancy")
    for company in ("c1", "c3"):
        a, b = handle_for(db0, company), handle_for(perturbed_db, company)
        for name in GOLD_METHODS:
            entry = tenancy0[company][name]
            sub = entry if isinstance(entry, dict) else {}
            got_a = project(a, name, sub, company)
            got_b = project(b, name, sub, company)
            assert got_a == got_b == expected(tenancy0[company], name), (company, name)
    a, b = handle_for(db0, "c2"), handle_for(perturbed_db, "c2")
    assert (a.count_documents(), b.count_documents()) == (100, 101)
    assert b.count_chunks() == a.count_chunks() + 3
    assert len(b.list_contracts()) == 16 and len(b.counterparties()) == 16
    assert b.count_documents() == tenancy_p["c2"]["count_documents"]
    assert b.count_chunks() == tenancy_p["c2"]["count_chunks"]
    assert b.list_contracts() == tenancy_p["c2"]["list_contracts"]
    assert b.counterparties() == sorted(tenancy_p["c2"]["counterparties"])
    ids_a = sorted(c.clause_id for c in a.search_chunks("terminate", 3))
    ids_b = sorted(c.clause_id for c in b.search_chunks("terminate", 3))
    assert ids_a == ids_b == sorted(tenancy0["c2"]["search_chunks"]["clause_ids"])


# --- case 31 ---------------------------------------------------------------------------------


def _ranking_db(tmp_path: Path) -> Path:
    return small_db(
        tmp_path / "rank.sqlite",
        [
            (
                "c1",
                "c1-contract-001",
                "Zed",
                [
                    ("c1-k01", "T", "alpha beta one two three four five six seven eight nine ten"),
                    ("c1-k02", "T", "alpha alpha alpha"),
                    ("c1-k03", "T", "nothing relevant at all"),
                    ("c1-k04", "T", "the agreement was terminated early"),
                    ("c1-k05", "T", "ending soon"),
                ],
            ),
            (
                "c1",
                "c1-contract-002",
                "Zed",
                [
                    ("c1-m03", "T", "same words"),
                    ("c1-m01", "T", "same words"),
                    ("c1-m02", "T", "same words"),
                ],
            ),
            ("c2", "c2-contract-001", "Zed", [("c2-k01", "T", "alpha beta alpha")]),
        ],
    )


def test_case31_ranking_rules(tmp_path: Path) -> None:
    h = handle_for(_ranking_db(tmp_path), "c1")
    q = "alpha beta"
    cos = {}
    for cid, text in (
        ("c1-k01", "alpha beta one two three four five six seven eight nine ten"),
        ("c1-k02", "alpha alpha alpha"),
    ):
        cos[cid] = stores.cosine(
            stores.embed(q), stores.embed(stores.chunk_embedding_text("Zed", "T", text))
        )
    assert cos["c1-k02"] > cos["c1-k01"]  # premise: the one-token chunk has the higher cosine
    assert [c.clause_id for c in h.search_chunks(q, 5)] == ["c1-k01", "c1-k02"]
    assert h.search_chunks("zzzzqqqq", 50) == []
    assert [c.clause_id for c in h.search_chunks("same words", 10)] == [
        "c1-m01",
        "c1-m02",
        "c1-m03",
    ]
    assert h.search_chunks(q, 3) == h.search_chunks(q, 3)
    assert h.search_chunks(q, 1) == h.search_chunks(q, 3)[:1]
    assert h.search_chunks("?!... --", 5) == []
    assert [c.clause_id for c in h.search_chunks("terminate", 5)] == ["c1-k04"]
    assert h.search_chunks("end", 5) == []
    assert all(c.company == "c1" for c in h.search_chunks("alpha", 50))


# --- case 32 ---------------------------------------------------------------------------------


def test_case32_argument_checks(tmp_path: Path) -> None:
    h = handle_for(_ranking_db(tmp_path), "c1")
    for bad_k in (0, 51, True, 2.0, "3"):
        with pytest.raises(ValueError):
            h.search_chunks("alpha", bad_k)  # type: ignore[arg-type]
    for bad_q in (None, 7, b"alpha"):
        with pytest.raises(ValueError):
            h.search_chunks(bad_q, 3)  # type: ignore[arg-type]
    for bad_id in ("", 7, None):
        with pytest.raises(ValueError):
            h.get_contract_chunks(bad_id)  # type: ignore[arg-type]
    with pytest.raises(ScopeUnreadable):
        object.__new__(ScopedStores).search_chunks("alpha", 0)
    assert len(h.search_chunks("alpha", 1)) == 1 and len(h.search_chunks("alpha", 50)) == 2


# --- case 33 ---------------------------------------------------------------------------------


def _bad_stores(tmp_path: Path) -> dict[str, Path]:
    paths: dict[str, Path] = {"missing": tmp_path / "missing.sqlite"}
    empty = tmp_path / "empty.sqlite"
    empty.write_bytes(b"")
    paths["empty file"] = empty
    garbage = tmp_path / "garbage.sqlite"
    garbage.write_bytes(b"this is not sqlite at all" * 20)
    paths["garbage"] = garbage
    v0 = tmp_path / "v0.sqlite"
    conn = sqlite3.connect(v0)
    conn.execute("CREATE TABLE documents (x)")
    conn.commit()
    conn.close()
    paths["version 0"] = v0
    nochunks = tmp_path / "nochunks.sqlite"
    conn = sqlite3.connect(nochunks)
    conn.execute("CREATE TABLE documents (x)")
    conn.execute("PRAGMA user_version = 2")
    conn.commit()
    conn.close()
    paths["no chunks table"] = nochunks
    nomarker = tmp_path / "nomarker.sqlite"
    conn = sqlite3.connect(nomarker)
    conn.executescript(stores.SCHEMA)
    conn.close()
    paths["no marker"] = nomarker
    return paths


def test_case33_unreadable_store(tmp_path: Path) -> None:
    paths = _bad_stores(tmp_path)
    before = {n: (sha(p) if p.exists() else None) for n, p in paths.items()}
    listing = sorted(p.name for p in tmp_path.iterdir())
    for name, path in paths.items():
        with pytest.raises(StoreUnreadable):
            Stores(path)
        with pytest.raises(StoreUnreadable):
            _scoped_stores(path, CompanyScope(company="c1"))
        with pytest.raises(ScopeUnreadable):
            _scoped_stores(path, None)  # type: ignore[arg-type]
        assert (sha(path) if path.exists() else None) == before[name], name
    assert sorted(p.name for p in tmp_path.iterdir()) == listing


# --- case 34 ---------------------------------------------------------------------------------


def _find_connect_calls(tree: ast.AST) -> list[tuple[ast.Call, bool]]:
    """Every `sqlite3.connect(...)` call, flagged True when it sits inside class StoreWriter."""
    found: list[tuple[ast.Call, bool]] = []

    def visit(node: ast.AST, inside: bool) -> None:
        if isinstance(node, ast.ClassDef):
            inside = inside or node.name == "StoreWriter"
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "connect"
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "sqlite3"
        ):
            found.append((node, inside))
        for child in ast.iter_child_nodes(node):
            visit(child, inside)

    visit(tree, False)
    return found


def _is_read_only_arg(call: ast.Call) -> bool:
    arg = call.args[0] if call.args else None
    return (
        isinstance(arg, ast.BinOp)
        and isinstance(arg.op, ast.Add)
        and isinstance(arg.right, ast.Constant)
        and isinstance(arg.right.value, str)
        and arg.right.value.endswith("?mode=ro")
    )


def test_case34_reads_cannot_write(db0: Path, tmp_path: Path) -> None:
    conn = sqlite3.connect(db0.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        with pytest.raises(sqlite3.OperationalError):
            conn.execute(
                "INSERT INTO documents (company, doc_id, type, path, raw_text) "
                "VALUES ('c1', 'x', 'invoice', 'p', 't')"
            )
    finally:
        conn.close()
    tree = ast.parse((PKG / "stores.py").read_text("utf-8"))
    calls = _find_connect_calls(tree)
    outside = [c for c, inside in calls if not inside]
    assert len(outside) >= 2 and all(_is_read_only_arg(c) for c in outside)
    assert any(inside for _, inside in calls)
    bad = ast.parse("import sqlite3\nsqlite3.connect(path)\n")
    assert not all(_is_read_only_arg(c) for c, _ in _find_connect_calls(bad))


def test_case34_writer_rules(tmp_path: Path) -> None:
    existing = tmp_path / "there.sqlite"
    existing.write_bytes(b"x")
    with pytest.raises(FileExistsError):
        StoreWriter(existing)
    db = tmp_path / "w.sqlite"
    with StoreWriter(db) as w:
        w.add_document(company="c1", doc_id="inv", doc_type="invoice", path="p", raw_text="t")
        w.add_document(
            company="c2",
            doc_id="con",
            doc_type="contract",
            path="p",
            raw_text="t",
            counterparty="Cp",
        )
        for company, doc_id in (("c1", "inv"), ("c1", "missing"), ("c1", "con")):
            with pytest.raises(ValueError):
                w.add_chunk(
                    company=company,
                    doc_id=doc_id,
                    clause_id="k",
                    ordinal=1,
                    counterparty="Cp",
                    title="t",
                    text="x",
                )
    Stores(db)


def test_case34_check_constraints(tmp_path: Path) -> None:
    conn = sqlite3.connect(tmp_path / "c.sqlite")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.executescript(stores.SCHEMA)
    insert = (
        "INSERT INTO documents (company, doc_id, type, path, raw_text, counterparty, "
        "unclassified_reason) VALUES (?, ?, ?, ?, ?, ?, ?)"
    )
    for row in (
        ("", "d", "invoice", "p", "t", None, None),
        ("  ", "d", "invoice", "p", "t", None, None),
        ("c1", "d", "memo", "p", "t", None, None),
        ("c1", "d", "invoice", "p", "t", "Cp", None),
        ("c1", "d", "contract", "p", "t", "Cp", "reply_unusable"),
        ("c1", "d", "contract", "p", "t", None, None),
    ):
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(insert, row)
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO chunks (company, clause_id, doc_id, ordinal, counterparty, title, text, "
            "vector) VALUES ('c1', 'k', 'nodoc', 1, 'Cp', 't', 'x', zeroblob(2048))"
        )
    conn.close()


# --- case 35 ---------------------------------------------------------------------------------

TABLE_REF = re.compile(r"\b(from|join)\s+(documents|chunks|fields)\b", re.IGNORECASE)
SQL_WORD = re.compile(
    r"\b(select|insert\s+into|update\s+\w+\s+set|delete\s+from|create\s+table)\b", re.IGNORECASE
)
WRITER_CONSTANTS = {
    "SCHEMA",
    "_INSERT_DOCUMENT",
    "_INSERT_CHUNK",
    "_INSERT_FIELD",
    "_INSERT_MARKER",
}


def _sql_problems(source: str) -> list[str]:
    tree = ast.parse(source)
    problems: list[str] = []
    allowed: dict[str, str] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
            if name in WRITER_CONSTANTS and isinstance(node.value, ast.Constant):
                allowed[name] = node.value.value
    for const in allowed.values():
        if re.search(r"\b(from|join)\b", const, re.IGNORECASE):
            problems.append("allow-listed constant contains from/join")
    allowed_values = set(allowed.values())
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            value = node.value
            if value in allowed_values:
                continue
            refs = len(TABLE_REF.findall(value))
            if refs and refs != len(re.findall(r"company = \?", value, re.IGNORECASE)):
                problems.append(f"unfiltered read: {value[:50]!r}")
        if isinstance(node, ast.JoinedStr):
            parts = "".join(
                v.value
                for v in node.values
                if isinstance(v, ast.Constant) and isinstance(v.value, str)
            )
            if SQL_WORD.search(parts) or TABLE_REF.search(parts):
                problems.append(f"SQL in an f-string: {parts[:40]!r}")
        if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Mod)):
            for side in (node.left, node.right):
                if (
                    isinstance(side, ast.Constant)
                    and isinstance(side.value, str)
                    and (SQL_WORD.search(side.value) or TABLE_REF.search(side.value))
                ):
                    problems.append(f"SQL built by an operator: {side.value[:40]!r}")
    return problems


def test_case35_every_read_is_filtered() -> None:
    assert _sql_problems((PKG / "stores.py").read_text("utf-8")) == []
    assert stores._STATEMENTS  # the scan has something to look at
    assert len([v for v in stores._STATEMENTS.values() if TABLE_REF.search(v)]) == 10


def test_case35_scan_can_fail() -> None:
    assert _sql_problems('Q = "SELECT * FROM chunks"\n')
    assert _sql_problems('Q = "select * from documents join chunks WHERE company = ?"\n')
    assert _sql_problems('x = 1\nQ = f"SELECT * FROM chunks WHERE company = {x}"\n')
    assert _sql_problems('Q = "SELECT * FROM " + t\n')
    assert _sql_problems('Q = "SELECT %s FROM chunks WHERE company = ?" % c\n')
    assert _sql_problems('Q = "SELECT * FROM fields WHERE company = ?"\n') == []
    assert _sql_problems('Q = "SELECT * FROM fields"\n')
    assert _sql_problems('Q = "select * from chunks WHERE company = ?"\n') == []


# --- cases 36, 37 ----------------------------------------------------------------------------


def test_case36_duckdb_installed() -> None:
    import duckdb

    assert duckdb.connect(":memory:").execute("select 42").fetchone() == (42,)
    data = tomllib.loads((REPO / "pyproject.toml").read_text("utf-8"))
    assert any(d.lower().startswith("duckdb") for d in data["project"]["dependencies"])


def _duckdb_importers(source_files: dict[Path, str]) -> list[Path]:
    """Files that import `duckdb`, by AST."""
    found: list[Path] = []
    for path, text in source_files.items():
        for node in ast.walk(ast.parse(text)):
            if isinstance(node, ast.Import) and any(
                a.name.split(".")[0] == "duckdb" for a in node.names
            ):
                found.append(path)
            if isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] == "duckdb":
                found.append(path)
    return found


def test_case37_duckdb_not_used_in_src() -> None:
    files = {p: p.read_text("utf-8") for p in PKG.rglob("*.py")}
    # Only `stores.py` may name duckdb (inside `build_sheets`); every other file still fails.
    assert {p.name for p in _duckdb_importers(files)} <= {"stores.py"}
    # ...and there only inside a function, never at module level (review TE-005).
    stores_tree = ast.parse(next(t for p, t in files.items() if p.name == "stores.py"))
    assert not _duckdb_importers(
        {
            Path("top"): "\n".join(
                ast.unparse(n)
                for n in stores_tree.body
                if isinstance(n, ast.Import | ast.ImportFrom)
            )
        }
    )


def test_case37b_planted_duckdb_import_in_tools_fails_the_scan() -> None:
    files = {p: p.read_text("utf-8") for p in PKG.rglob("*.py")}
    tools_path = PKG / "tools.py"
    files[tools_path] = "import duckdb\n" + files[tools_path]
    assert "tools.py" in {p.name for p in _duckdb_importers(files)}
    assert not {p.name for p in _duckdb_importers(files)} <= {"stores.py"}


# --- case 38 ---------------------------------------------------------------------------------


def _is_connection_like(value: object) -> bool:
    return isinstance(value, sqlite3.Connection | sqlite3.Cursor)


@pytest.mark.parametrize("company", COMPANIES)
def test_case38_handle_holds_no_connection(
    company: str, db0: Path, tenancy0: dict[str, Any]
) -> None:
    # `__closure__` of the stored function is out of reach of this check, as the plan says.
    handle = handle_for(db0, company)
    assert set(vars(handle)) == {"_run"}
    db_strings = {str(db0), str(db0.resolve())}
    for value in vars(handle).values():
        assert not _is_connection_like(value) and not isinstance(value, Path)
        assert not (isinstance(value, str) and value in db_strings)
    for name in dir(handle):
        try:
            value = getattr(handle, name)
        except Exception:  # noqa: BLE001 - getattr failures are ignored by the case
            continue
        assert not _is_connection_like(value), name
        assert not isinstance(value, Path), name
        assert not (isinstance(value, str) and value in db_strings), name
        if name.startswith("__") or not callable(value):
            continue
        try:
            params = inspect.signature(value).parameters.values()
        except (TypeError, ValueError):
            continue
        if any(
            p.default is p.empty and p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)
            for p in params
        ):
            continue
        assert not _is_connection_like(value()), name
    for hidden in ("_connect", "_scope", "_db_path", "close", "connection"):
        assert not hasattr(ScopedStores, hidden)
    with pytest.raises(KeyError):
        handle._run("SELECT 1")  # type: ignore[attr-defined]
    run = handle._run  # type: ignore[attr-defined]
    for name, params in {
        "count_documents": (),
        "count_chunks": (),
        "list_contracts": (),
        "counterparties": (),
        "contract_chunks": (f"{company}-contract-001",),
        "all_chunks": (),
    }.items():
        rows = run(name, params)
        assert rows, name
        if name in ("contract_chunks", "all_chunks"):
            assert {r[2] for r in rows} == {company}
        elif name == "list_contracts":
            # No company column in these rows; the doc id carries the company.
            assert all(r[0].startswith(f"{company}-") for r in rows)
    assert run("count_documents")[0][0] == tenancy0[company]["count_documents"]
    assert run("count_chunks")[0][0] == tenancy0[company]["count_chunks"]


# --- case 40 ---------------------------------------------------------------------------------

TOPIC_WORDS = [
    "terminate",
    "payment",
    "confidential",
    "liability",
    "governing",
    "renew",
    "warrant",
    "deliver",
    "penalt",
    "audit",
    "résili",
    "paiement",
    "confidentiel",
    "responsabilité",
    "applicable",
    "renouvel",
    "garantie",
    "livraison",
    "pénalité",
]


def _load_names() -> Any:
    spec = importlib.util.spec_from_file_location(
        "corpus_names_for_test", DA_ROOT / "evals" / "corpus" / "corpus_names.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_case40_stopword_lists() -> None:
    assert (len(STOPWORDS_EN), len(STOPWORDS_FR), len(STOPWORDS_LEGAL)) == (54, 45, 10)
    assert (
        frozenset(["ltd", "gmbh", "sas", "sarl", "sa", "srl", "bv", "ab", "ag", "sl"])
        == STOPWORDS_LEGAL
    )
    for lst in (STOPWORDS_EN, STOPWORDS_FR, STOPWORDS_LEGAL):
        assert isinstance(lst, frozenset)
        for word in lst:
            assert stores.tokenise(word) == [word], word
    assert STOPWORDS == STOPWORDS_EN | STOPWORDS_FR | STOPWORDS_LEGAL
    for name in _load_names().COMPANIES:
        assert stores.tokenise(name)[-1] in STOPWORDS_LEGAL, name
    assert len(set(TOPIC_WORDS)) == 19
    for topic in TOPIC_WORDS:
        assert topic not in STOPWORDS, topic
        for stop in STOPWORDS:
            if len(stop) >= 5:
                assert not topic.startswith(stop) and not stop.startswith(topic), (stop, topic)
    assert "terminate" not in STOPWORDS


def test_case40_all_stopword_queries_return_nothing(db0: Path, tenancy0: dict[str, Any]) -> None:
    h = handle_for(db0, "c1")
    for query in ("the of and", "What does the contract say about", "le la les de"):
        assert h.search_chunks(query, 3) == [], query
    planted = sorted(tenancy0["c1"]["search_chunks"]["clause_ids"])
    assert sorted(c.clause_id for c in h.search_chunks("terminate", 3)) == planted
    # the same three clauses; their order may differ, since the stopword is still in the vector
    assert sorted(c.clause_id for c in h.search_chunks("the terminate", 3)) == planted


# --- case 41 ---------------------------------------------------------------------------------

# The plan's stopword lists, copied as literals (the oracle must not import them from stores).
ORACLE_STOP = frozenset(
    [
        "a",
        "an",
        "and",
        "any",
        "are",
        "as",
        "at",
        "be",
        "been",
        "between",
        "by",
        "contract",
        "did",
        "do",
        "does",
        "each",
        "for",
        "from",
        "if",
        "in",
        "is",
        "it",
        "its",
        "may",
        "no",
        "not",
        "of",
        "on",
        "or",
        "per",
        "say",
        "says",
        "shall",
        "such",
        "that",
        "the",
        "their",
        "then",
        "there",
        "these",
        "they",
        "this",
        "those",
        "to",
        "under",
        "was",
        "were",
        "what",
        "which",
        "who",
        "whom",
        "will",
        "with",
        "about",
        "a",
        "au",
        "aux",
        "avec",
        "ce",
        "ces",
        "cette",
        "contrat",
        "d",
        "de",
        "des",
        "du",
        "elle",
        "en",
        "est",
        "et",
        "il",
        "l",
        "la",
        "le",
        "les",
        "ne",
        "n",
        "ou",
        "par",
        "pas",
        "pour",
        "prévoit",
        "qu",
        "que",
        "qui",
        "quoi",
        "s",
        "sa",
        "se",
        "ses",
        "son",
        "sont",
        "sujet",
        "sur",
        "un",
        "une",
        "dans",
        "à",
        "être",
        "ltd",
        "gmbh",
        "sas",
        "sarl",
        "sa",
        "srl",
        "bv",
        "ab",
        "ag",
        "sl",
    ]
)
TOPIC_STEM = {
    "penalties": "penalt",
    "audit": "audit",
    "warranty": "warrant",
    "delivery": "deliver",
    "renewal": "renew",
}


def _company_chunks(corpus: Path, company: str) -> list[tuple[str, str, str, set[str]]]:
    out = []
    for rec in contract_records(corpus, company):
        for c in rec["clauses"]:
            tokens = set(own_tokens(f"{rec['counterparty']} {c['title']} {c['text']}"))
            out.append((c["clause_id"], rec["doc_id"], rec["counterparty"], tokens))
    return out


@pytest.mark.parametrize("company", COMPANIES)
def test_case41_real_no_clause_question(company: str, db0: Path, corpus_seed0: Path) -> None:
    row = next(
        r
        for r in gold(corpus_seed0, "questions")
        if r["kind"] == "no_clause" and r["company"] == company
    )
    question = row["question"]
    cp = re.fullmatch(r"What does the contract with (.+) say about .+\?", question)
    assert cp, question
    counterparty = cp.group(1)
    chunks = _company_chunks(corpus_seed0, company)
    q_tokens = own_tokens(question)
    oracle = {cid for cid, _, _, toks in chunks if own_match(q_tokens, toks, ORACLE_STOP)}
    h = handle_for(db0, company)
    result = h.search_chunks(question, 50)
    # Not []: the counterparty is kept, so [] from search_chunks cannot be slice 1b's abstain
    # signal for a natural question; 1b must abstain on evidence (no chunk carries the topic).
    assert result
    ids = {c.clause_id for c in result}
    assert ids <= oracle and len(result) == min(50, len(oracle))
    asked = {cid for cid, _, cpn, _ in chunks if cpn == counterparty}
    assert asked and asked <= oracle
    stem = TOPIC_STEM[row["topic"]]
    for chunk in result:
        assert not any(t.startswith(stem) for t in own_tokens(chunk.text)), chunk.clause_id
    assert [c.clause_id for c in result] == [c.clause_id for c in h.search_chunks(question, 50)]


# --- case 42 ---------------------------------------------------------------------------------


def _shared_db(path: Path) -> Path:
    with StoreWriter(path) as w:
        for company, cp, word in (("c1", "Alpha Works", "alpha"), ("c2", "Gamma Works", "gamma")):
            w.add_document(
                company=company,
                doc_id="shared-contract-001",
                doc_type="contract",
                path="p",
                raw_text="t",
                counterparty=cp,
            )
            for i in (1, 2):
                w.add_chunk(
                    company=company,
                    doc_id="shared-contract-001",
                    clause_id=f"shared-contract-001-k0{i}",
                    ordinal=i,
                    counterparty=cp,
                    title=f"Clause {i}",
                    text=f"{word} may terminate this agreement, item {i}.",
                )
        with pytest.raises(sqlite3.IntegrityError):
            w.add_document(
                company="c1",
                doc_id="shared-contract-001",
                doc_type="contract",
                path="p",
                raw_text="t",
                counterparty="Alpha Works",
            )
        with pytest.raises(sqlite3.IntegrityError):
            w.add_chunk(
                company="c1",
                doc_id="shared-contract-001",
                clause_id="shared-contract-001-k01",
                ordinal=9,
                counterparty="Alpha Works",
                title="Dup",
                text="dup",
            )
    return path


def test_case42_repeated_ids_do_not_leak(tmp_path: Path) -> None:
    db = _shared_db(tmp_path / "shared.sqlite")
    for company, cp, word, other in (
        ("c1", "Alpha Works", "alpha", "gamma"),
        ("c2", "Gamma Works", "gamma", "alpha"),
    ):
        h = handle_for(db, company)
        found = h.search_chunks("terminate", 5)
        assert len(found) == 2
        assert {c.counterparty for c in found} == {cp}
        assert all(word in c.text and other not in c.text for c in found)
        assert h.search_chunks(word, 5) and h.search_chunks(other, 5) == []
        got = h.get_contract_chunks("shared-contract-001")
        assert [(c.ordinal, c.company) for c in got] == [(1, company), (2, company)]
        assert all(word in c.text for c in got)
        assert h.list_contracts() == ["shared-contract-001"]
        assert h.counterparties() == [cp]
        assert h.count_documents() == 1 and h.count_chunks() == 2


# --- the source scans (cases 44, 45) ---------------------------------------------------------

SESSION_WIRING_MODULES: frozenset[str] = frozenset({"query/session.py"})
SESSION_WIRING_IDENTIFIERS: frozenset[str] = frozenset({"_for_scope"})


def _is_stores_module(module: str | None) -> bool:
    return bool(module) and module.split(".")[-1] == "stores"  # type: ignore[union-attr]


def scan_writer_imports(root: Path) -> list[str]:
    """Modules other than stores.py and ingest/ that reach for StoreWriter."""
    found: list[str] = []
    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(root)
        if rel.name == "stores.py" and len(rel.parts) == 1:
            continue
        if rel.parts and rel.parts[0] == "ingest":
            continue
        for node in ast.walk(ast.parse(path.read_text("utf-8"))):
            if isinstance(node, ast.ImportFrom) and _is_stores_module(node.module):
                if any(a.name in ("StoreWriter", "*") for a in node.names):
                    found.append(str(rel))
            elif (isinstance(node, ast.Attribute) and node.attr == "StoreWriter") or (
                isinstance(node, ast.Name) and node.id == "StoreWriter"
            ):
                found.append(str(rel))
    return sorted(set(found))


def test_case44_only_ingest_writes(tmp_path: Path) -> None:
    assert scan_writer_imports(PKG) == []
    tree = tmp_path / "pkg"
    (tree / "ingest").mkdir(parents=True)
    (tree / "stores.py").write_text("class StoreWriter: ...\n", "utf-8")
    (tree / "ingest" / "ok.py").write_text("from pkg.stores import StoreWriter\n", "utf-8")
    (tree / "bad_from.py").write_text("from pkg.stores import StoreWriter\n", "utf-8")
    (tree / "bad_attr.py").write_text("from pkg import stores\nw = stores.StoreWriter\n", "utf-8")
    (tree / "bad_star.py").write_text("from pkg.stores import *\n", "utf-8")
    (tree / "fine.py").write_text("from pkg.stores import Stores\n", "utf-8")
    assert scan_writer_imports(tree) == ["bad_attr.py", "bad_from.py", "bad_star.py"]


def _annotation_nodes(tree: ast.AST) -> set[int]:
    ids: set[int] = set()
    roots: list[ast.AST] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.AnnAssign) or (
            isinstance(node, ast.arg) and node.annotation is not None
        ):
            roots.append(node.annotation)
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.returns is not None:
            roots.append(node.returns)
    for root in roots:
        ids.update(id(n) for n in ast.walk(root))
    return ids


PRIVATE_BUILDERS = {"_for_scope", "_scoped_stores", "_make_runner"}


def scan_scope_access(root: Path) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(root)
        if str(rel) == "stores.py":
            continue
        tree = ast.parse(path.read_text("utf-8"))
        annotations = _annotation_nodes(tree)
        for node in ast.walk(tree):
            if isinstance(node, ast.Name | ast.Attribute):
                ident = node.id if isinstance(node, ast.Name) else node.attr
                if ident in PRIVATE_BUILDERS and not (
                    str(rel) in SESSION_WIRING_MODULES and ident in SESSION_WIRING_IDENTIFIERS
                ):
                    found.append((str(rel), f"names {ident}"))
                if ident == "ScopedStores" and id(node) not in annotations:
                    found.append((str(rel), "uses ScopedStores outside an annotation"))
            if isinstance(node, ast.ImportFrom) and _is_stores_module(node.module):
                for alias in node.names:
                    if alias.name.startswith("_"):
                        found.append((str(rel), f"imports {alias.name}"))
    return sorted(set(found))


def test_case45_scope_is_not_obtainable() -> None:
    assert (
        frozenset({"query/session.py"}) == SESSION_WIRING_MODULES
        and frozenset({"_for_scope"}) == SESSION_WIRING_IDENTIFIERS
    )
    assert scan_scope_access(PKG) == []
    tree = ast.parse((PKG / "stores.py").read_text("utf-8"))
    classes = {n.name: n for n in tree.body if isinstance(n, ast.ClassDef)}
    for node in classes["Stores"].body:
        if isinstance(node, ast.FunctionDef) and not node.name.startswith("_"):
            assert "ScopedStores" not in ast.dump(node.returns or ast.Constant(None)), node.name
    assert not any(
        isinstance(n, ast.FunctionDef) and n.name == "__init__"
        for n in classes["ScopedStores"].body
    )


def test_case45_scan_can_fail(tmp_path: Path) -> None:
    (tmp_path / "stores.py").write_text("class ScopedStores: ...\n", "utf-8")
    planted = {
        "calls_for_scope.py": "def f(s, sc):\n    return s._for_scope(sc)\n",
        "imports_builder.py": "from pkg.stores import _scoped_stores\n",
        "imports_runner.py": "from pkg.stores import _make_runner\n",
        "calls_class.py": "from pkg.stores import ScopedStores\nx = ScopedStores(1, 2)\n",
        "new_class.py": ("from pkg.stores import ScopedStores\nh = object.__new__(ScopedStores)\n"),
        "module_runner.py": "from pkg import stores\nr = stores._make_runner(1, 2)\n",
        "alias.py": "from pkg import stores as st\nx = st.ScopedStores\n",
    }
    for name, source in planted.items():
        (tmp_path / name).write_text(source, "utf-8")
    (tmp_path / "annotated.py").write_text(
        "from pkg.stores import ScopedStores\n\n\ndef f(h: ScopedStores) -> ScopedStores:\n"
        "    y: ScopedStores = h\n    return y\n",
        "utf-8",
    )
    reported = {rel for rel, _ in scan_scope_access(tmp_path)}
    assert reported == set(planted)


# --- case 49 ---------------------------------------------------------------------------------


def test_case49_unknown_counterparty_with_held_out_topic(db0: Path, corpus_seed0: Path) -> None:
    files = sorted((corpus_seed0 / "corpus" / "c1" / "contract").glob("*.txt"))
    assert files
    held: set[str] = set()
    for f in files:  # the whole rendered file: a stricter premise than the chunk fields
        held.update(own_tokens(f.read_text("utf-8")))
    assert "foo" not in held and "quux" not in held

    def holds(word: str) -> bool:
        return any(c == word or (len(word) >= 5 and c.startswith(word)) for c in held)

    first = next(
        r
        for r in gold(corpus_seed0, "questions")
        if r["kind"] == "no_clause" and r["company"] == "c1"
    )
    candidates = [first["topic"], *TOPIC_WORDS]
    word = next(w for w in candidates if not holds(w))
    assert word not in ORACLE_STOP
    h = handle_for(db0, "c1")
    question = f"What does the contract with Foo Quux Ltd say about {word}?"
    assert h.search_chunks(question, 50) == []
    cp = contract_records(corpus_seed0, "c1")[0]["counterparty"]
    known = " ".join(cp.split()[:-1]) + " Holdings"
    control = h.search_chunks(f"What does the contract with {known} say about {word}?", 50)
    assert control
