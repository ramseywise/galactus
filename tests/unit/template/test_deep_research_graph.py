"""The real deep research graph, loaded by file path (the agents directory is not importable here)."""

from __future__ import annotations

import ast
import importlib.util
import json
from collections import Counter
from pathlib import Path

import pytest
from core.research.budget import Budget
from core.research.nodes import Deps, initial_state
from core.research.offline import OfflineCorpus
from core.research.ports import Reply
from core.research.scripted import ScriptedModel, claims_reply

ROOT = Path(__file__).resolve().parents[2].parent
GRAPH_FILE = (
    ROOT
    / "template/_scaffold/{{ py_project_root }}/{{ ai_source_root }}/agents/deep_research/graph.py"
)
Q = "What was the revenue in 2023?"
GOOD = {
    "claim": "Revenue in 2023 was 40 million",
    "source_id": "src-1",
    "quote": "Revenue in 2023 was 40 million.",
}
DOC = {
    "id": "doc-1",
    "title": "Revenue report",
    "text": "Revenue in 2023 was 40 million. Headcount in 2023 was 5.",
}
DOC2 = {
    "id": "doc-2",
    "title": "Offices",
    "text": "Offices are in Oslo. Revenue in 2023 was reported there.",
}


def price(model, i, o):
    return None if model != "m" else (i + 5 * o) / 1e6


def load_graph_module():
    spec = importlib.util.spec_from_file_location("deep_research_graph_under_test", GRAPH_FILE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def make(tmp_path):
    for doc in (DOC, DOC2):
        (tmp_path / f"{doc['id']}.json").write_text(json.dumps(doc))
    corpus = OfflineCorpus(tmp_path)
    graph_mod = load_graph_module()

    def build(model, **kw):
        budget = Budget("m", kw.pop("max_usd", 0.05), kw.pop("max_steps", 8), 20000, 1000, price)
        deps = Deps(search=corpus, model=model, budget=budget, **kw)
        return graph_mod.build_graph(deps), deps

    return build


def test_graph_compiles_and_has_the_five_nodes(make):
    graph, _ = make(ScriptedModel())
    nodes = set(graph.get_graph().nodes)
    assert {"plan", "search", "read", "cite", "verify"} <= nodes


def test_graph_trace_is_plan_search_read_cite_verify_on_the_happy_path(make):
    graph, _ = make(ScriptedModel(cite=[claims_reply(GOOD)]))
    out = graph.invoke(initial_state(Q))
    assert [e["name"] for e in out["trace"]] == ["plan", "search", "read", "cite", "verify"]
    assert {e["origin"] for e in out["trace"]} == {"node"}
    assert len(out["kept"]) == 1 and out["partial"] is False


def test_graph_returns_partial_flag_on_step_cap(make):
    graph, _ = make(ScriptedModel(cite=[claims_reply(GOOD)]), max_steps=2)
    out = graph.invoke(initial_state(Q))
    assert out["partial"] is True and out["stop_reason"] == "step_cap" and len(out["kept"]) == 1
    out = make(ScriptedModel(), max_steps=1)[0].invoke(initial_state(Q))
    assert (
        out["partial"] is True
        and out["stop_reason"] == "step_cap"
        and out["abstain_reason"] == "no_documents"
    )


def test_graph_file_imports_nothing_from_agents():
    tree = ast.parse(GRAPH_FILE.read_text())
    modules = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0, "a relative import would need the agents package"
            modules.append(node.module or "")
    roots = {m.split(".")[0] for m in modules}
    assert roots <= {"__future__", "functools", "langgraph", "core"}, roots
    assert not [m for m in modules if m.startswith("agents")]


def test_graph_has_no_parallel_branches(make):
    graph, _ = make(ScriptedModel())
    edges = graph.get_graph().edges
    plain = Counter(e.source for e in edges if not e.conditional)
    assert all(n == 1 for n in plain.values()), plain
    assert {e.source for e in edges if e.conditional} == {"read"}
    assert {e.target for e in edges if e.conditional} == {"search", "cite"}


def test_graph_makes_no_model_call_after_an_unmetered_stop(make):
    model = ScriptedModel(plan=[Reply(["revenue 2023"], (None, None))], cite=[claims_reply(GOOD)])
    graph, deps = make(model, use_model_planning=True)
    out = graph.invoke(initial_state(Q))
    assert deps.budget.unmetered and out["stop_reason"] == "unreadable_usage"
    assert model.plan_calls == 1 and model.cite_calls == 0
    assert out["abstain_reason"] == "budget" and out["partial"] is True
