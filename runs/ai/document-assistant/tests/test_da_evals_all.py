"""Slice 4: failure labels, the agreement check and `--stage all` (cases 01 to 68).

Cases 01 to 56 cover the scorecard (failure labels, row records, the combined writer, the
five-stage run, process level and boundaries); cases 57 to 68 cover the query graph's routing of
the three shapes. The eval modules are loaded by path under unique names, lazily, so a missing
file fails its own cases and not collection.
"""

from __future__ import annotations

import ast
import hashlib
import importlib.util
import io
import json
import os
import re
import subprocess
import sys
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

pytest_plugins = ["da_shared_fixtures"]
pytestmark = pytest.mark.usefixtures("_offline")

DA_ROOT = Path(__file__).resolve().parents[1]
EVALS = DA_ROOT / "evals"
SRC = DA_ROOT / "src"
RUN_FILE = EVALS / "run.py"
REPO_ROOT = DA_ROOT.parents[2]
ARGV = ["--stage", "all", "--dry-run"]

sys.path.insert(0, str(SRC)) if str(SRC) not in sys.path else None

from document_assistant.gateway import FakeGateway  # noqa: E402
from document_assistant.query.input_checks import resolve  # noqa: E402
from document_assistant.records import GatewayResponse  # noqa: E402
from test_da_tool_schemas import (  # noqa: E402
    K01_TEXT,
    POMERELLE,
    Q_CONF,
    Q_TERM,
    build_tiny_store,
    handle,
)


def _load(name: str, filename: str) -> ModuleType:
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, EVALS / filename)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(name, None)
        raise
    return module


def sc() -> ModuleType:
    return _load("da_evals_scorecard", "scorecard.py")


def fl() -> ModuleType:
    return _load("da_evals_failure_labels", "failure_labels.py")


def ag() -> ModuleType:
    return _load("da_evals_agreement", "agreement.py")


def rn() -> ModuleType:
    return _load("da_evals_run", "run.py")


# --- Step 1: failure labels and the agreement check (cases 01 to 11) --------------------------


def facts(**kw: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "shape": "clause",
        "answerable": True,
        "correct": False,
        "gold_in_store": True,
        "counterparty": "Pomerelle Dask SAS",
        "gold_in_top_k": True,
    }
    base.update(kw)
    return base


def label(outcome: str, reason: str | None, pool: str = "answerable", **kw: Any) -> Any:
    return fl().failure_label(pool, outcome, reason, facts(**kw))


def test_case01_label_table_answerable() -> None:
    table = [
        ("refused", "gateway_error", "refusal"),
        ("refused", "cap_unreadable", "refusal"),
        ("refused", "recursion_limit", "refusal"),
        ("abstained", "quote_not_found", "citation_hallucination"),
        ("abstained", "unsupported_figure", "unsupported_claim"),
        ("abstained", "no_topic_evidence", "unsupported_claim"),
        ("abstained", "empty_answer", "unsupported_claim"),
        ("abstained", "foreign_supplier_in_answer", "unsupported_claim"),
        ("abstained", "no_quote", "wrong_escalation"),
        ("abstained", "no_hits", "wrong_escalation"),
        ("abstained", "cap_calls", "wrong_escalation"),
        ("abstained", "unresolved_entity", "wrong_escalation"),
        ("answered", None, "unsupported_claim"),
    ]
    for outcome, reason, want in table:
        assert label(outcome, reason) == want, (outcome, reason)
    assert label("answered", None, correct=True) is None


def test_case02_precedence_and_ingest_kinds() -> None:
    assert label("abstained", "quote_not_found", gold_in_store=False) == "source_missing"
    assert label("abstained", "no_quote", gold_in_top_k=False) == "rank_miss"
    assert label("refused", "gateway_error", gold_in_store=False) == "refusal"
    kinds = {
        "stored_wrong": "unsupported_claim",
        "low_on_clean": "wrong_escalation",
        "unclassified": "schema_violation",
        "misclassified": "unsupported_claim",
    }
    for kind, want in kinds.items():
        got = fl().failure_label(
            "ingest",
            "answered",
            None,
            {"shape": "ingest", "answerable": True, "correct": False, "kind": kind},
        )
        assert got == want, kind


def test_case03_correct_first_and_outcome_gates() -> None:
    assert label("answered", None, correct=True, gold_in_store=False) is None
    assert label("abstained", None, correct=True, gold_in_top_k=False) is None
    assert label("answered", None, gold_in_top_k=False) == "unsupported_claim"
    assert label("answered", None, gold_in_store=False) == "unsupported_claim"
    assert label("abstained", "no_quote", gold_in_top_k=False) == "rank_miss"
    assert label("abstained", "no_quote", gold_in_store=False) == "source_missing"
    assert label("refused", "gateway_error") == "refusal"


def test_case04_no_answer_pool() -> None:
    kw = {"answerable": False}
    assert label("answered", None, "no_answer", **kw) == "wrong_escalation"
    assert label("abstained", "no_quote", "no_answer", correct=True, **kw) is None
    assert label("refused", "gateway_error", "no_answer", **kw) == "refusal"
    got = fl().failure_label(
        "no_answer",
        "abstained",
        "no_documents_in_period",
        {"shape": "fields", "answerable": False, "correct": False},
    )
    assert got == "wrong_escalation"


def test_case05_per_shape_facts() -> None:
    for shape in ("fields", "computation"):
        base = {"shape": shape, "answerable": True, "correct": False}
        f = fl().failure_label
        assert f("answerable", "abstained", "unsupported_figure", base) == "unsupported_claim"
        assert f("answerable", "abstained", "no_tool_result", base) == "wrong_escalation"
        assert f("answerable", "answered", None, base) == "unsupported_claim"
    bare = {"shape": "clause", "answerable": True, "correct": False}
    with pytest.raises(fl().UnlabelledMiss):
        fl().failure_label("answerable", "abstained", "no_quote", bare)
    with pytest.raises(fl().UnlabelledMiss):
        fl().failure_label("answerable", "abstained", "no_quote", {**bare, "gold_in_store": None})
    unresolved = facts(counterparty=None, gold_in_top_k=None)
    assert fl().failure_label("answerable", "abstained", "unresolved_entity", unresolved) == (
        "wrong_escalation"
    )
    with pytest.raises(fl().UnlabelledMiss):
        label("abstained", "unresolved_entity", gold_in_top_k=None)


def test_case06_unlabelled_miss_raises() -> None:
    with pytest.raises(fl().UnlabelledMiss):
        label("exploded", None)
    with pytest.raises(fl().UnlabelledMiss):
        fl().failure_label("answerable", "abstained", "no_quote", {"shape": "clause"})
    with pytest.raises(fl().UnlabelledMiss):
        fl().failure_label("nowhere", "abstained", "no_quote", facts())


def test_case07_label_set_equals_the_spec() -> None:
    spec = REPO_ROOT / ".claude" / "specs" / "agent-eval.md"
    assert tuple(sorted(fl().spec_labels(spec))) == tuple(sorted(fl().LABELS))
    assert len(fl().LABELS) == 8
    seen = {
        label("refused", "x"),
        label("abstained", "quote_not_found"),
        label("abstained", "unsupported_figure"),
        label("abstained", "no_quote"),
        label("abstained", "bad_reply"),
        label("abstained", "no_quote", gold_in_store=False),
        label("abstained", "no_quote", gold_in_top_k=False),
    }
    assert seen <= set(fl().LABELS)


def graph_reasons() -> set[str]:
    """Abstain reasons written as literals in graph.py and input_checks.py, by AST."""
    found: set[str] = set()
    tree = ast.parse((SRC / "document_assistant" / "query" / "graph.py").read_text())
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = getattr(node.func, "id", getattr(node.func, "attr", None))
        if name == "_stop" and len(node.args) > 1:
            first, second = node.args[0], node.args[1]
            if (
                isinstance(first, ast.Constant)
                and first.value == "abstained"
                and isinstance(second, ast.Constant)
            ):
                found.add(second.value)
        if name == "QueryResult":
            kws = {k.arg: k.value for k in node.keywords}
            out, why = kws.get("outcome"), kws.get("reason")
            if (
                isinstance(out, ast.Constant)
                and out.value == "abstained"
                and isinstance(why, ast.Constant)
            ):
                found.add(why.value)
    tree = ast.parse((SRC / "document_assistant" / "query" / "input_checks.py").read_text())
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and getattr(node.func, "id", None) == "EntityUnresolved"
            and node.args
            and isinstance(node.args[0], ast.Constant)
        ):
            found.add(node.args[0].value)
    return found


def collected_reasons() -> set[str]:
    from document_assistant.ingest import sheets
    from document_assistant.query import output_checks as oc

    comp = _load("da_evals_computation", "computation.py")
    _load("da_evals_scorecard", "scorecard.py")
    return (
        graph_reasons()
        | set(oc.CHECK_REASONS)
        | set(oc.FIELDS_CHECK_REASONS)
        | set(oc.COMPUTATION_REASONS)
        | set(comp.TOOL_REASONS)
        | set(sheets.WHY_CODES)
        | {"cap_reached"}
    )


def test_case08_reason_tables_pinned_to_code() -> None:
    sets = fl().REASON_SETS
    for i, a in enumerate(sets):
        for b in sets[i + 1 :]:
            assert not (a & b)
    every = set().union(*sets)
    collected = collected_reasons()
    assert collected, "the scan collected nothing"
    for reason in sorted(collected):
        owners = [s for s in sets if reason in s]
        assert len(owners) == 1, f"{reason} is in {len(owners)} sets"
    assert not [r for r in collected | {"planted_reason"} if r not in every] == []
    assert every >= collected


def test_case09_pure_stdlib() -> None:
    stdlib = set(sys.stdlib_module_names) | {"__future__"}
    for name in ("failure_labels.py", "agreement.py"):
        source = (EVALS / name).read_text()
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                roots = [a.name.split(".")[0] for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                roots = [(node.module or "").split(".")[0]]
            else:
                roots = []
            assert set(roots) <= stdlib, (name, roots)
            if isinstance(node, ast.arg):
                assert node.arg != "gateway"
        for banned in ("anthropic", "os.environ", "getenv"):
            assert banned not in source, (name, banned)


def _rows(n: int, labels: tuple[str, ...] = ("good", "bad")) -> list[dict[str, str]]:
    return [
        {"question": f"q{i}", "answer": f"a{i}", "human_label": labels[i % len(labels)]}
        for i in range(n)
    ]


def test_case10_agreement_statuses(tmp_path: Path) -> None:
    a = ag()
    path = tmp_path / "x.json"
    assert a.agreement_status(tmp_path / "missing.json") == "absent"
    path.write_text("not json")
    assert a.agreement_status(path) == "unreadable"
    path.write_text(json.dumps({"rows": []}))
    assert a.agreement_status(path) == "unreadable"
    path.write_text(json.dumps([{"question": "q", "answer": "a"}]))
    assert a.agreement_status(path) == "unreadable"
    path.write_text(json.dumps([{"question": 1, "answer": "a", "human_label": "good"}]))
    assert a.agreement_status(path) == "unreadable"
    path.write_text(json.dumps([{"question": "q", "answer": True, "human_label": "good"}]))
    assert a.agreement_status(path) == "unreadable"
    path.write_text(json.dumps(_rows(199)))
    assert a.agreement_status(path) == "insufficient"
    path.write_text(json.dumps(_rows(300, ("good",))))
    assert a.agreement_status(path) == "insufficient"
    path.write_text(json.dumps(_rows(200)))
    assert a.agreement_status(path) == "present"


def test_case11_real_tree_has_no_agreement_set() -> None:
    a = ag()
    assert a.agreement_status(a.AGREEMENT_FILE) == "absent"
    assert a.AGREEMENT_FILE.parent.name == "agreement"
    assert a.AGREEMENT_FILE.parent.parent == EVALS
