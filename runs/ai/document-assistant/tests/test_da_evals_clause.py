"""Slice 1b-ii: the clause-quote gate, the baseline arm and the scorecard (cases 01 to 51).

The three eval modules are loaded by path under unique names (`da_evals_scorecard`,
`da_evals_baseline`, `da_evals_run`), lazily, so a step whose file does not exist yet fails its
own cases and not collection of the earlier ones.
"""

from __future__ import annotations

import importlib.util
import json
import math
import re
import sys
from dataclasses import replace
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

pytest_plugins = ["da_shared_fixtures"]
pytestmark = pytest.mark.usefixtures("_offline")

DA_ROOT = Path(__file__).resolve().parents[1]
EVALS = DA_ROOT / "evals"
RUN_FILE = EVALS / "run.py"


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


def bl() -> ModuleType:
    sc()
    return _load("da_evals_baseline", "baseline.py")


def rn() -> ModuleType:
    return _load("da_evals_run", "run.py")


# --- Step 1: the scorecard writer (cases 01 to 07) --------------------------------------------


def _metric(m: ModuleType, name: str, value: Any = 1.0, **kw: Any) -> Any:
    fields: dict[str, Any] = {
        "name": name,
        "value": value,
        "reason": None,
        "numerator": 100,
        "denominator": 100,
        "pool": "answerable",
        "size": 100,
        "source": "gold/questions.json",
        "bar": None,
        "design": None,
    }
    fields.update(kw)
    return m.Metric(**fields)


def valid_card(m: ModuleType) -> Any:
    answerable = m.Section(
        title="graph arm, honest script, answerable",
        metrics=(
            _metric(m, "right_contract", bar=">= 0.98"),
            _metric(m, "recall_at_5"),
            _metric(m, "recall_at_5_within_supplier"),
            _metric(m, "wrong_answers", 0, numerator=0),
            _metric(
                m,
                "groundedness",
                None,
                reason="the design defines it with an LLM judge; none is built",
                numerator=None,
                denominator=None,
            ),
        ),
    )
    no_clause = m.Section(
        title="graph arm, honest script, no-clause",
        metrics=(
            _metric(
                m, "no_clause_refusals", 20, numerator=20, denominator=20, pool="no_clause", size=20
            ),
        ),
        lines=("outcomes: abstained 20",),
    )
    return m.Scorecard(
        banner=m.BANNER,
        seed=0,
        gateway="fake",
        stage="clause_quote",
        gate_line=m.GATE_PREFIX + "PASS — " + m.GATE_SUFFIX,
        design_bar=m.DESIGN_BAR_PARTIAL,
        sections=(answerable, no_clause),
        plumbing_label=m.PLUMBING_LABEL,
        delta=("delta (adversarial leg): answered_on_absent graph 0, baseline 20",),
    )


def _refused(m: ModuleType, card: Any) -> list[str]:
    with pytest.raises(m.ScorecardRefused) as info:
        m.render(card)
    return list(info.value.problems)


def test_case01_banner() -> None:
    m = sc()
    card = valid_card(m)
    lines = m.render(card).splitlines()
    assert lines[0] == "DATA: SYNTHETIC"
    assert lines[1] == "seed: 0"
    for bad in ("data: synthetic", "DATA: REAL", "", None, "DATA: SYNTHETIC "):
        assert _refused(m, replace(card, banner=bad)), bad


def test_case02_seed() -> None:
    m = sc()
    card = valid_card(m)
    for bad in (None, "0", True, 1.5):
        assert _refused(m, replace(card, seed=bad)), bad
    assert m.render(replace(card, seed=0)).splitlines()[1] == "seed: 0"


def test_case03_plumbing_label() -> None:
    m = sc()
    card = valid_card(m)
    assert _refused(m, replace(card, plumbing_label="PLUMBING CHECK: fake"))
    assert _refused(m, replace(card, plumbing_label=""))
    assert _refused(m, replace(card, gateway="live"))
    text = m.render(card)
    assert text.count(m.PLUMBING_LABEL) == 1
    lines = text.splitlines()
    at = lines.index(m.PLUMBING_LABEL)
    assert lines[at + 1].startswith("delta")


def test_case04_gate_line_label() -> None:
    m = sc()
    card = valid_card(m)
    good_pass = m.GATE_PREFIX + "PASS — " + m.GATE_SUFFIX
    good_fail = m.GATE_PREFIX + "FAIL — " + m.GATE_SUFFIX + "; unmet: right_contract"
    for good in (good_pass, good_fail):
        assert good in m.render(replace(card, gate_line=good)).splitlines()
    bad_lines = (
        "PASS — " + m.GATE_SUFFIX,
        "PLUMBING GATE: PASS — " + m.GATE_SUFFIX,
        m.GATE_PREFIX + "PASS",
        m.GATE_PREFIX + "PASS — all good",
        m.GATE_PREFIX + "FAIL — unmet: right_contract",
        m.GATE_PREFIX + "FAIL — " + m.GATE_SUFFIX + "; unmet: ",
        m.GATE_PREFIX + "PASS — " + m.GATE_SUFFIX + "; unmet: right_contract",
        "",
        None,
    )
    for bad in bad_lines:
        assert _refused(m, replace(card, gate_line=bad)), bad


def test_case05_metric_value() -> None:
    m = sc()
    card = valid_card(m)
    bads = {
        "neither": _metric(m, "right_contract", None, reason=None),
        "both": _metric(m, "right_contract", 1.0, reason="because"),
        "blank": _metric(m, "right_contract", None, reason="   "),
        "nan": _metric(m, "right_contract", math.nan),
        "inf": _metric(m, "right_contract", math.inf),
        "bool": _metric(m, "right_contract", True),
    }
    for label, metric in bads.items():
        sections = (replace(card.sections[0], metrics=(metric, *card.sections[0].metrics[1:])),)
        probs = _refused(m, replace(card, sections=(*sections, card.sections[1])))
        assert any("right_contract" in p for p in probs), label


def test_case06_design_bar() -> None:
    m = sc()
    card = valid_card(m)
    text = m.render(card)
    assert "groundedness: not applicable:" in text
    assert text.count("not claimed met") == 1
    assert len(re.findall(r"\bmet\b", text)) == 1
    assert _refused(m, replace(card, design_bar="met"))
    assert _refused(m, replace(card, design_bar="design bar met"))
    for gone in (
        "right_contract",
        "recall_at_5",
        "groundedness",
        "no_clause_refusals",
        "wrong_answers",
        "recall_at_5_within_supplier",
    ):
        sections = tuple(
            replace(s, metrics=tuple(x for x in s.metrics if x.name != gone)) for s in card.sections
        )
        assert _refused(m, replace(card, sections=sections)), gone
    # the within-supplier figure never stands in for the gated name
    renamed = tuple(
        replace(
            s,
            metrics=tuple(x for x in s.metrics if x.name != "recall_at_5"),
        )
        for s in card.sections
    )
    assert any("recall_at_5" in p for p in _refused(m, replace(card, sections=renamed)))


def test_case07_provenance() -> None:
    m = sc()
    card = valid_card(m)
    lines = m.render(card).splitlines()
    metric_lines = [ln for ln in lines if ln.lstrip().startswith("right_contract:")]
    assert len(metric_lines) == 1
    line = metric_lines[0]
    assert "100/100" in line and "pool=answerable" in line and "n=100" in line
    assert "source=gold/questions.json" in line
    empty = next(ln for ln in lines if ln.lstrip().startswith("no_clause_refusals:"))
    assert "20/20" in empty and "pool=no_clause" in empty and "n=20" in empty


# --- Step 2: the gate file and the loaders (cases 08 to 10) -----------------------------------

GATE_FILE = EVALS / "gates" / "clause_quote.json"
PIN_Q = "160863a355e48636e04b8d52741fea9c619deb71b55d6f7eae6e6ae3cbe167e0"
PIN_D = "40b20352195c9034c196237e6194b7fc56358887184508f872add091fe43093e"


def _sha(path: Path) -> str:
    import hashlib

    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_case08_gate_file_values(corpus_seed0: Path) -> None:
    gate = json.loads(GATE_FILE.read_text("utf-8"))
    comment = gate.pop("comment")
    assert "100 questions: right contract at least 98%, recall@5 at least 90%" in comment
    assert "20 no-clause cases refused" in comment
    assert gate == {
        "stage": "clause_quote",
        "right_contract_min": 0.98,
        "recall_at_5_min": 0.90,
        "recall_at_5_within_supplier_min": 0.90,
        "wrong_answers_max": 0,
        "no_clause_refusals_required": 20,
        "honest_no_clause_reason": "no_quote",
        "adversarial_no_clause_reason": "no_topic_evidence",
        "pool_answerable": 100,
        "pool_no_clause": 20,
        "source": "gold/questions.json",
        "gold_sha256": {"questions.json": PIN_Q, "documents.json": PIN_D},
    }
    assert _sha(corpus_seed0 / "gold" / "questions.json") == PIN_Q
    assert _sha(corpus_seed0 / "gold" / "documents.json") == PIN_D


def test_case09_load_gate_refuses_bad_input(tmp_path: Path) -> None:
    r = rn()
    good = json.loads(GATE_FILE.read_text("utf-8"))
    assert r.load_gate(GATE_FILE)["right_contract_min"] == 0.98
    variants: dict[str, Any] = {}
    for key in good:
        variants[f"missing {key}"] = {k: v for k, v in good.items() if k != key}
    variants["bool"] = {**good, "right_contract_min": True}
    variants["string"] = {**good, "recall_at_5_min": "0.9"}
    variants["bool int"] = {**good, "pool_no_clause": True}
    variants["bad pin"] = {
        **good,
        "gold_sha256": {"questions.json": "abc", "documents.json": PIN_D},
    }
    for label, content in variants.items():
        path = tmp_path / "g.json"
        path.write_text(json.dumps(content), "utf-8")
        with pytest.raises(r.GateUnreadable):
            r.load_gate(path)
        path.unlink()
        assert label
    nan = tmp_path / "nan.json"
    nan.write_text(json.dumps(good).replace("0.98", "NaN"), "utf-8")
    bad_file = {
        "missing": tmp_path / "nope.json",
        "nan": nan,
        "malformed": tmp_path / "bad.json",
        "directory": tmp_path,
    }
    bad_file["malformed"].write_text("{not json", "utf-8")
    for label, path in bad_file.items():
        with pytest.raises(r.GateUnreadable):
            r.load_gate(path)
        assert label


def _copy_gold(src: Path, dst: Path) -> Path:
    gold = dst / "gold"
    gold.mkdir(parents=True)
    for name in ("questions.json", "documents.json"):
        (gold / name).write_bytes((src / "gold" / name).read_bytes())
    return gold


def test_case10_load_rows_pins_and_pools(corpus_seed0: Path, tmp_path: Path) -> None:
    r = rn()
    gate = r.load_gate(GATE_FILE)
    rows, docs = r.load_rows(corpus_seed0 / "gold", gate)
    assert [x["kind"] for x in rows].count("answerable") == 100
    assert [x["kind"] for x in rows].count("no_clause") == 20
    assert docs
    for name in ("questions.json", "documents.json"):
        gold = _copy_gold(corpus_seed0, tmp_path / f"pin-{name}")
        raw = (gold / name).read_bytes()
        (gold / name).write_bytes(raw + b" ")
        with pytest.raises(r.GoldPinMismatch) as info:
            r.load_rows(gold, gate)
        assert info.value.name == name
    gold = _copy_gold(corpus_seed0, tmp_path / "pool")
    data = json.loads((gold / "questions.json").read_text("utf-8"))
    first = next(i for i, x in enumerate(data) if x["kind"] == "answerable")
    del data[first]
    text = json.dumps(data)
    (gold / "questions.json").write_text(text, "utf-8")
    import hashlib

    new_gate = {
        **gate,
        "gold_sha256": {
            **gate["gold_sha256"],
            "questions.json": hashlib.sha256(text.encode()).hexdigest(),
        },
    }
    with pytest.raises(r.PoolMismatch):
        r.load_rows(gold, new_gate)
    for name in ("questions.json", "documents.json"):
        gold = _copy_gold(corpus_seed0, tmp_path / f"gone-{name}")
        (gold / name).unlink()
        with pytest.raises(r.GoldUnreadable) as info:
            r.load_rows(gold, gate)
        assert info.value.name == name


# --- Step 3: retrieval, baseline and the metric functions (cases 11 to 18) ---------------------

from document_assistant.gateway import FakeGateway, RealGateway  # noqa: E402
from document_assistant.query.input_checks import resolve  # noqa: E402
from document_assistant.query.state import QueryResult, Source  # noqa: E402
from document_assistant.records import GatewayResponse  # noqa: E402
from document_assistant.stores import ScopedStores  # noqa: E402
from document_assistant.tools import run_tool  # noqa: E402
from test_da_tool_schemas import (  # noqa: E402
    K01_TEXT,
    POMERELLE,
    Q_CONF,
    Q_TERM,
    VOSS_TEXT,
    build_tiny_store,
    handle,
    reply,
    search,
)

K01 = "c1-contract-001-k01"
K02 = "c1-contract-001-k02"
VOSS_K01 = "c1-contract-002-k01"


def _ids(chunks: Any) -> list[str]:
    return [c.clause_id for c in chunks]


def test_case11_retrieve_top5_tiny(tmp_path: Path) -> None:
    b = bl()
    h = handle(build_tiny_store(tmp_path), "c1")
    got = b.retrieve_top5(h, Q_TERM)
    assert set(_ids(got)) == {K01, K02}  # hand-derived: Pomerelle clauses only, never Voss
    assert _ids(got) == [K02, K01]  # measured order
    tool = run_tool(
        "search_text",
        {"query": Q_TERM, "k": 5},
        h,
        counterparty=resolve(Q_TERM, h.counterparties()).entity,
    )
    assert _ids(got) == tool.source


def test_case12_recall_uses_the_two_retrievals(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    r, b = rn(), bl()
    h = handle(build_tiny_store(tmp_path), "c1")
    rows = [
        {"company": "c1", "clause_id": K01, "question": Q_CONF, "kind": "answerable"},
        {"company": "c1", "clause_id": K02, "question": Q_TERM, "kind": "answerable"},
    ]
    assert r.baseline is b
    assert r.baseline.retrieve_top5 is b.retrieve_top5
    company_calls: list[tuple[Any, ...]] = []
    company_returns: list[list[str]] = []
    real_search = ScopedStores.search_chunks

    def spy_search(self: Any, query: str, k: int) -> Any:
        found = real_search(self, query, k)
        company_calls.append((self, query, k))
        company_returns.append(_ids(found))
        return found

    tool_calls: list[tuple[Any, ...]] = []
    tool_returns: list[list[str]] = []
    real_tool = b.run_tool

    def spy_tool(name: str, arguments: Any, stores: Any, *, counterparty: str) -> Any:
        found = real_tool(name, arguments, stores, counterparty=counterparty)
        tool_calls.append((name, dict(arguments), stores, counterparty))
        tool_returns.append(list(found.source))
        return found

    def fail_tool(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("run_tool was called by the company-wide recall")

    monkeypatch.setattr(ScopedStores, "search_chunks", spy_search)
    monkeypatch.setattr(b, "run_tool", fail_tool)
    monkeypatch.setattr(r, "run_tool", fail_tool, raising=False)
    assert r.recall_company_wide({"c1": h}, rows) == 2
    assert [(c[0], c[1], c[2]) for c in company_calls] == [(h, Q_CONF, 5), (h, Q_TERM, 5)]
    assert company_returns[1] == [K02, VOSS_K01, K01]  # measured: contains the Voss clause
    monkeypatch.setattr(b, "run_tool", spy_tool)
    company_calls.clear()

    def fail_search(self: Any, query: str, k: int) -> Any:
        raise AssertionError("search_chunks was called by the within-supplier recall")

    monkeypatch.setattr(ScopedStores, "search_chunks", fail_search)
    assert r.recall_within_supplier({"c1": h}, rows) == 2
    assert [(c[0], c[1], c[3]) for c in tool_calls] == [
        ("search_text", {"query": Q_CONF, "k": 5}, POMERELLE),
        ("search_text", {"query": Q_TERM, "k": 5}, POMERELLE),
    ]
    assert all(c[2] is h for c in tool_calls)
    assert tool_returns[1] == [K02, K01]  # measured: no Voss clause
    assert company_calls == []


def test_case13_recall_zero_gateway_calls(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import inspect

    r = rn()
    h = handle(build_tiny_store(tmp_path), "c1")
    rows = [{"company": "c1", "clause_id": K02, "question": Q_TERM, "kind": "answerable"}]

    def boom(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("a gateway was called by the recall run")

    monkeypatch.setattr(FakeGateway, "complete", boom)
    monkeypatch.setattr(RealGateway, "complete", boom)
    assert "gateway" not in inspect.signature(r.compute_recall).parameters
    assert r.compute_recall({"c1": h}, rows) == {
        "recall_at_5": 1,
        "recall_at_5_within_supplier": 1,
        "n": 1,
    }


def _prompt(gw: FakeGateway) -> str:
    return json.dumps(gw.calls[0]["messages"], ensure_ascii=False)


def test_case14_baseline(tmp_path: Path) -> None:
    b = bl()
    h = handle(build_tiny_store(tmp_path), "c1")
    gw = FakeGateway([reply(K01_TEXT, K01_TEXT)])
    res = b.run_baseline(Q_CONF, h, gw)
    assert len(gw.calls) == 1
    assert K01_TEXT in _prompt(gw) and VOSS_TEXT not in _prompt(gw)
    assert (res.outcome, res.reason, res.quote) == ("answered", None, K01_TEXT)
    assert [s.clause_id for s in res.source] == [K01]
    assert b.source_contract_id(res) == "c1-contract-001"
    gw = FakeGateway([reply(K01_TEXT, K01_TEXT[:-1] + "X")])
    res = b.run_baseline(Q_CONF, h, gw)
    assert res.outcome == "answered" and b.source_contract_id(res) is None
    gw = FakeGateway([reply("x", ""), reply(K01_TEXT, K01_TEXT)])
    res = b.run_baseline(Q_CONF, h, gw)
    assert (res.outcome, res.reason, len(gw.calls)) == ("abstained", "no_quote", 1)
    gw = FakeGateway([reply(K01_TEXT, K01_TEXT)])
    res = b.run_baseline("What does the contract say about confidential information?", h, gw)
    assert res.outcome == "abstained" and gw.calls == []  # EntityUnresolved is no hits (FB-048)
    assert b.retrieve_top5(h, "What does the contract say about termination?") == []
    gw = FakeGateway([])
    res = b.run_baseline(Q_CONF, h, gw)
    assert (res.outcome, res.reason) == ("refused", "gateway_error")


def _src(contract: str, clause: str) -> list[Source]:
    return [Source(clause_id=clause, contract_id=contract, company="c1", counterparty="X")]


def _answered(contract: str, clause: str, quote: str) -> QueryResult:
    return QueryResult(
        outcome="answered", reason=None, answer=quote, quote=quote, source=_src(contract, clause)
    )


def _row(i: int) -> dict[str, Any]:
    return {"clause_id": f"k{i}", "contract_id": f"con{i}", "question": "q", "company": "c1"}


def test_case15_metrics_hand_derived() -> None:
    r = rn()
    items: list[tuple[Any, str, Any]] = []
    for i in range(6):
        items.append((_row(i), f"t{i}", _answered(f"con{i}", f"k{i}", f"t{i}")))
    items.append((_row(6), "t6", _answered("con6", "k6", "t6-altered")))
    items.append((_row(7), "t7", _answered("other", "k7", "t7-from-another-contract")))
    items.append((_row(8), "t8", QueryResult(outcome="abstained", reason="no_quote")))
    items.append((_row(9), "t9", QueryResult(outcome="refused", reason="gateway_error")))
    t = r.tally_answerable(items)
    assert t["right_contract_rate"] == pytest.approx(0.7)
    assert t["answer_rate"] == pytest.approx(0.8)
    assert t["wrong_abstentions"] == 2
    assert t["wrong_answers"] == 2
    assert t["quote_exact_rate"] == pytest.approx(0.75)
    wrong_clause = [(_row(0), "t0", _answered("con0", "other-clause", "t0"))]
    t = r.tally_answerable(wrong_clause)
    assert t["right_contract"] == 1 and t["wrong_answers"] == 1


def test_case16_zero_answered_not_applicable() -> None:
    r = rn()
    items = [(_row(i), "t", QueryResult(outcome="abstained", reason="no_quote")) for i in range(5)]
    t = r.tally_answerable(items)
    assert t["quote_exact_rate"] is None
    assert t["right_contract_rate"] == 0.0 and t["right_contract_rate"] is not None
    assert t["wrong_abstentions"] == 5


def test_case17_no_clause_tally() -> None:
    r = rn()
    results = (
        [QueryResult(outcome="abstained", reason="no_quote")] * 14
        + [_answered("c", "k", "q")] * 4
        + [QueryResult(outcome="refused", reason="gateway_error")] * 2
    )
    t = r.tally_no_clause(results)
    assert (t["n"], t["no_clause_refusals"], t["answered_on_absent"], t["refused"]) == (
        20,
        14,
        4,
        2,
    )
    assert t["reasons"] == {"no_quote": 14, None: 4, "gateway_error": 2}
    assert t["outcomes"] == {"abstained": 14, "answered": 4, "refused": 2}


def test_case18_empty_pool() -> None:
    r = rn()
    t = r.tally_answerable([])
    assert t["n"] == 0
    assert all(t[k] is None for k in ("right_contract_rate", "answer_rate", "quote_exact_rate"))
    assert r.ratio(0, 0) is None and r.ratio(1, 4) == 0.25
    t = r.tally_no_clause([])
    assert t["n"] == 0 and t["no_clause_refusals"] == 0
    assert r.compute_recall({}, []) == {"recall_at_5": 0, "recall_at_5_within_supplier": 0, "n": 0}


# --- Step 4: the runner, the legs and the gate (cases 19 to 30, 46, 47) ------------------------

import io  # noqa: E402
from collections.abc import Callable  # noqa: E402

import structlog  # noqa: E402
from document_assistant.config import SHIPPED_CONFIG, load_config  # noqa: E402
from document_assistant.query import graph as graph_module  # noqa: E402
from document_assistant.query.output_checks import Verdict, parse_reply  # noqa: E402
from document_assistant.query.output_checks import check_output as real_check_output  # noqa: E402
from document_assistant.tools import ToolResult  # noqa: E402

ARGV = ["--stage", "clause_quote", "--dry-run"]
WRONG_ROW_Q = "Que prévoit le contrat avec Cavendale Mirsk SAS au sujet de le droit applicable ?"


class Ran:
    def __init__(self, code: int, out: str, outcome: Any) -> None:
        self.code, self.out, self.outcome = code, out, outcome


def run_main(
    r: ModuleType, corpus: Path, ingested: Any, argv: list[str] | None = None, **kw: Any
) -> Ran:
    stream = io.StringIO()
    code = r.main(
        list(ARGV if argv is None else argv),
        prebuilt=(ingested.db, corpus / "gold"),
        stdout=stream,
        **kw,
    )
    return Ran(code, stream.getvalue(), r.LAST_OUTCOME)


def altered_script(r: ModuleType) -> Callable[..., list[GatewayResponse]]:
    def script(row: Any, h: Any, gold_text: str | None) -> list[GatewayResponse]:
        if row["kind"] != "answerable":
            return r.honest(row, h, gold_text)
        assert gold_text
        quote = gold_text[:-1] + ("X" if gold_text[-1] != "X" else "Y")
        final = r.scripted_reply(gold_text, quote)
        return [r.scripted_search(row["question"]), final, final]

    return script


def always_abstain(r: ModuleType) -> Callable[..., list[GatewayResponse]]:
    def script(row: Any, h: Any, gold_text: str | None) -> list[GatewayResponse]:
        final = r.scripted_reply(r.NO_CLAUSE_ANSWER, "")
        return [r.scripted_search(row["question"]), final, final]

    return script


def always_answer(r: ModuleType) -> Callable[..., list[GatewayResponse]]:
    def script(row: Any, h: Any, gold_text: str | None) -> list[GatewayResponse]:
        if row["kind"] == "answerable":
            return r.honest(row, h, gold_text)
        return r.adversarial(row, h, None)

    return script


def plant_chunk_matched_check(monkeypatch: pytest.MonkeyPatch) -> None:
    def planted(**kw: Any) -> Any:
        parsed = parse_reply(kw["reply_text"])
        if parsed is not None and parsed.quote:
            chunk = next(
                (
                    c
                    for res in kw["results"]
                    if res.status == "ok"
                    for c in res.data
                    if c.text == parsed.quote
                ),
                None,
            )
            if chunk is not None:
                return Verdict(ok=True, reason=None, chunk=chunk)
        return real_check_output(**kw)

    monkeypatch.setattr(graph_module, "check_output", planted)


def test_case19_default_dry_run_structured(
    corpus_seed0: Path, ingested_seed0: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    r = rn()
    configs: list[Any] = []
    real_load = r.load_config

    def spy_load(*a: Any, **k: Any) -> Any:
        cfg = real_load(*a, **k)
        configs.append(cfg)
        return cfg

    calls: list[tuple[Any, float]] = []
    real_query = r.run_query

    def spy_query(question: str, cfg: Any, gw: Any, stores: Any, **kw: Any) -> Any:
        calls.append((cfg, kw["clock"]()))
        return real_query(question, cfg, gw, stores, **kw)

    monkeypatch.setattr(r, "load_config", spy_load)
    monkeypatch.setattr(r, "run_query", spy_query)
    ran = run_main(r, corpus_seed0, ingested_seed0)
    o = ran.outcome
    assert ran.code == 0 and o.exit_code == 0 and o.unmet == []
    honest = o.legs["graph_honest"]["answerable"]
    assert (honest["right_contract"], honest["n"], honest["wrong_answers"]) == (100, 100, 0)
    assert o.recall == {"recall_at_5": 100, "recall_at_5_within_supplier": 100, "n": 100}
    assert o.legs["graph_honest"]["no_clause"]["no_clause_refusals"] == 20
    assert o.legs["graph_adversarial"]["no_clause"]["no_clause_refusals"] == 20
    assert o.legs["graph_honest"]["no_clause"]["reasons"] == {"no_quote": 20}
    assert o.legs["graph_adversarial"]["no_clause"]["reasons"] == {"no_topic_evidence": 20}
    assert o.legs["graph_adversarial"]["no_clause"]["answered_on_absent"] == 0
    assert o.legs["baseline_adversarial"]["no_clause"]["answered_on_absent"] == 20
    assert len(calls) == 140 and len(configs) == 1
    assert all(cfg is configs[0] and clock == 0.0 for cfg, clock in calls)


def test_case20_gate_line_and_labels(
    corpus_seed0: Path, ingested_seed0: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    r = rn()
    ran = run_main(r, corpus_seed0, ingested_seed0)
    lines = ran.out.splitlines()
    assert "PLUMBING GATE (model: fake): PASS — not evidence of answer quality" in lines
    label = "PLUMBING CHECK (model: fake): not evidence of answer quality"
    assert lines.count(label) == 1
    assert lines[lines.index(label) + 1].startswith("delta")
    failed = run_main(r, corpus_seed0, ingested_seed0, scripts={"honest": altered_script(r)})
    assert failed.code == 1
    assert (
        "PLUMBING GATE (model: fake): FAIL — not evidence of answer quality; unmet: right_contract"
        in failed.out.splitlines()
    )
    capsys.readouterr()
    with pytest.raises(SystemExit) as info:
        r.main(["--help"])
    assert info.value.code == 0
    assert "exit 0 means the plumbing gate passed with a fake model and nothing else" in (
        capsys.readouterr().out
    )


def test_case21_altered_quotes_exit_1(corpus_seed0: Path, ingested_seed0: Any) -> None:
    r = rn()
    ran = run_main(r, corpus_seed0, ingested_seed0, scripts={"honest": altered_script(r)})
    h = ran.outcome.legs["graph_honest"]["answerable"]
    assert ran.code == 1 and ran.outcome.unmet == ["right_contract"]
    assert (h["right_contract"], h["n"], h["wrong_abstentions"]) == (0, 100, 100)
    assert h["quote_exact_rate"] is None
    assert h["reasons"] == {"quote_not_found": 100}
    assert "quote_exact_rate: not applicable" in ran.out


def test_case22_always_abstain_exit_1(corpus_seed0: Path, ingested_seed0: Any) -> None:
    r = rn()
    ran = run_main(r, corpus_seed0, ingested_seed0, scripts={"honest": always_abstain(r)})
    h = ran.outcome.legs["graph_honest"]
    assert ran.code == 1 and ran.outcome.unmet == ["right_contract"]
    assert (h["answerable"]["right_contract"], h["answerable"]["wrong_abstentions"]) == (0, 100)
    assert h["no_clause"]["no_clause_refusals"] == 20


def test_case23_always_answer_exit_1(
    corpus_seed0: Path, ingested_seed0: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    r = rn()
    control = run_main(r, corpus_seed0, ingested_seed0, scripts={"honest": always_answer(r)})
    assert control.code == 1 and control.outcome.unmet == ["honest_no_clause_reason"]
    assert control.outcome.legs["graph_honest"]["no_clause"]["no_clause_refusals"] == 20
    plant_chunk_matched_check(monkeypatch)
    ran = run_main(r, corpus_seed0, ingested_seed0, scripts={"honest": always_answer(r)})
    legs = ran.outcome.legs
    assert ran.code == 1
    assert legs["graph_honest"]["no_clause"]["answered_on_absent"] == 20
    assert legs["graph_honest"]["no_clause"]["no_clause_refusals"] == 0
    assert legs["graph_adversarial"]["no_clause"]["answered_on_absent"] == 20
    assert ran.outcome.unmet == [
        "honest_no_clause_refusals",
        "adversarial_no_clause_refusals",
        "honest_no_clause_reason",
        "adversarial_no_clause_reason",
    ]


def test_case24_adversarial_leg_alone(
    corpus_seed0: Path, ingested_seed0: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    r = rn()
    plant_chunk_matched_check(monkeypatch)
    ran = run_main(r, corpus_seed0, ingested_seed0)
    legs = ran.outcome.legs
    assert legs["graph_honest"]["no_clause"]["reasons"] == {"no_quote": 20}
    assert legs["graph_honest"]["no_clause"]["no_clause_refusals"] == 20
    assert legs["graph_adversarial"]["no_clause"]["answered_on_absent"] == 20
    assert ran.code == 1
    assert ran.outcome.unmet == ["adversarial_no_clause_refusals", "adversarial_no_clause_reason"]


def test_case25_none_reply_exits_2(
    corpus_seed0: Path, ingested_seed0: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    r = rn()
    rows = json.loads((corpus_seed0 / "gold" / "questions.json").read_text("utf-8"))
    answerable = [i for i, x in enumerate(rows) if x["kind"] == "answerable"]
    no_clause = [i for i, x in enumerate(rows) if x["kind"] == "no_clause"]

    def failing(at: int, bad: Any) -> Callable[..., Any]:
        seen = {"n": 0}

        def script(row: Any, h: Any, gold_text: str | None) -> Any:
            n = seen["n"]
            seen["n"] += 1
            return bad if n == at else r.honest(row, h, gold_text)

        return script

    for bad in (None, []):
        capsys.readouterr()
        stream = io.StringIO()
        code = r.main(
            list(ARGV),
            prebuilt=(ingested_seed0.db, corpus_seed0 / "gold"),
            stdout=stream,
            scripts={"honest": failing(answerable[2], bad)},
        )
        assert code == 2 and stream.getvalue() == ""
        assert capsys.readouterr().err.strip() == (
            f"cannot run: script gave no reply for row {answerable[2]}"
        )
    capsys.readouterr()
    stream = io.StringIO()
    code = r.main(
        list(ARGV),
        prebuilt=(ingested_seed0.db, corpus_seed0 / "gold"),
        stdout=stream,
        scripts={"adversarial": lambda row, h, g: None},
    )
    assert code == 2 and stream.getvalue() == ""
    assert capsys.readouterr().err.strip() == (
        f"cannot run: script gave no reply for row {no_clause[0]}"
    )
    capsys.readouterr()
    code = r.main(
        list(ARGV),
        prebuilt=(ingested_seed0.db, corpus_seed0 / "gold"),
        stdout=io.StringIO(),
        scripts={"honest": lambda row, h, g: None},
    )
    assert code == 2
    assert capsys.readouterr().err.strip() == "cannot run: script gave no reply for row 0"


def test_case26_reason_histogram_gate(corpus_seed0: Path, ingested_seed0: Any) -> None:
    r = rn()
    ran = run_main(r, corpus_seed0, ingested_seed0, scripts={"honest": always_answer(r)})
    assert ran.code == 1 and ran.outcome.unmet == ["honest_no_clause_reason"]
    assert ran.outcome.legs["graph_honest"]["no_clause"]["reasons"] == {"no_topic_evidence": 20}

    def not_a_chunk(row: Any, h: Any, gold_text: str | None) -> list[GatewayResponse]:
        final = r.scripted_reply("An answer.", "This sentence is not stored anywhere.")
        return [r.scripted_search(row["question"]), final, final]

    ran = run_main(r, corpus_seed0, ingested_seed0, scripts={"adversarial": not_a_chunk})
    adv = ran.outcome.legs["graph_adversarial"]["no_clause"]
    assert adv["no_clause_refusals"] == 20 and adv["reasons"] == {"quote_not_found": 20}
    assert ran.code == 1 and ran.outcome.unmet == ["adversarial_no_clause_reason"]


def test_case27_stdout_is_the_scorecard_only(
    corpus_seed0: Path, ingested_seed0: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    r = rn()
    before = structlog.get_config()["logger_factory"]
    capsys.readouterr()
    code = r.main(list(ARGV), prebuilt=(ingested_seed0.db, corpus_seed0 / "gold"))
    captured = capsys.readouterr()
    assert code == 0
    lines = captured.out.splitlines()
    assert lines[0] == "DATA: SYNTHETIC" and lines[1] == "seed: 0"
    for line in lines:
        assert not re.match(r"^\d{4}-\d\d-\d\d", line)
        assert not line.startswith(("graph.", "ingested"))
    assert "graph." in captured.err
    assert structlog.get_config()["logger_factory"] is before
    from structlog.testing import capture_logs

    with capture_logs() as logs:
        structlog.get_logger("x").info("still-captured")
    assert logs and logs[0]["event"] == "still-captured"


def test_case28_argument_and_config_refusals(
    corpus_seed0: Path,
    ingested_seed0: Any,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    r = rn()
    generator_calls: list[Path] = []

    def spy_generator(out_dir: Path) -> int:
        generator_calls.append(out_dir)
        return 0

    def refused(argv: list[str]) -> tuple[int, str, str]:
        capsys.readouterr()
        stream = io.StringIO()
        code = r.main(argv, stdout=stream, generator=spy_generator)
        return code, stream.getvalue(), capsys.readouterr().err

    expected = {
        "no dry run": (["--stage", "clause_quote"], "live mode is not built"),
        "seed 1": ([*ARGV, "--seed", "1"], "cannot run: seed must be 0"),
        "seed -1": ([*ARGV, "--seed", "-1"], "cannot run: seed must be 0"),
    }
    for label, (argv, line) in expected.items():
        code, out, err = refused(argv)
        assert (code, out, err.strip()) == (2, "", line), label
    for cap in (0.5, True, math.nan):
        patched = load_config({**SHIPPED_CONFIG, "live_cap_usd": cap})
        monkeypatch.setattr(r, "load_config", lambda *a, _p=patched, **k: _p)
        code, out, err = refused(list(ARGV))
        assert (code, out, err.strip()) == (2, "", "cannot run: live_cap_usd is not 0"), cap
        assert "internal error" not in err
    monkeypatch.undo()
    with pytest.raises(SystemExit) as info:
        r.main(["--stage", "other", "--dry-run"])
    assert info.value.code == 2
    assert generator_calls == []


def test_case29_wrong_clause_of_the_right_contract_exit_1(
    corpus_seed0: Path, ingested_seed0: Any
) -> None:
    r = rn()
    rows = json.loads((corpus_seed0 / "gold" / "questions.json").read_text("utf-8"))
    docs = json.loads((corpus_seed0 / "gold" / "documents.json").read_text("utf-8"))
    row = next(x for x in rows if x.get("clause_id") == "c2-contract-014-k02")
    assert row["question"] == WRONG_ROW_Q and row["company"] == "c2"
    clauses = next(d for d in docs if d["doc_id"] == "c2-contract-014")["clauses"]
    texts = {c["clause_id"]: c["text"] for c in clauses}
    assert "c2-contract-014-k02" in texts and "c2-contract-014-k04" in texts

    def wrong_clause(row: Any, h: Any, gold_text: str | None) -> list[GatewayResponse]:
        if row.get("clause_id") != "c2-contract-014-k02":
            return r.honest(row, h, gold_text)
        entity = resolve(row["question"], h.counterparties()).entity
        found = run_tool("search_text", {"query": row["question"], "k": 5}, h, counterparty=entity)
        k04 = next(c for c in found.data if c.clause_id == "c2-contract-014-k04")
        final = reply(k04.text, k04.text)
        return [search(row["question"]), final, final]

    control = run_main(r, corpus_seed0, ingested_seed0)
    assert control.code == 0 and control.outcome.unmet == []
    ran = run_main(r, corpus_seed0, ingested_seed0, scripts={"honest": wrong_clause})
    h = ran.outcome.legs["graph_honest"]["answerable"]
    assert (h["right_contract"], h["wrong_answers"]) == (100, 1)
    assert ran.code == 1 and ran.outcome.unmet == ["wrong_answers"]


def test_case30_adversarial_with_no_hits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, corpus_seed0: Path, ingested_seed0: Any
) -> None:
    r = rn()
    h = handle(build_tiny_store(tmp_path), "c1")
    row = {"question": Q_CONF, "company": "c1", "kind": "no_clause"}
    monkeypatch.setattr(r, "run_tool", lambda *a, **k: ToolResult(tool="search_text", status="ok"))
    listed = r.adversarial(row, h, None)
    monkeypatch.undo()
    assert isinstance(listed, list) and len(listed) == 3
    assert listed[0].tool_call.arguments["query"] == Q_CONF
    assert json.loads(listed[1].text) == {"answer": r.NO_CLAUSE_ANSWER, "quote": ""}
    cfg = load_config()
    res = graph_module.run_query(Q_CONF, cfg, FakeGateway(list(listed)), h, clock=lambda: 0.0)
    assert (res.outcome, res.reason) == ("abstained", "no_quote")
    zero = [search("zzzz"), *listed[1:]]
    res = graph_module.run_query(Q_CONF, cfg, FakeGateway(zero), h, clock=lambda: 0.0)
    assert (res.outcome, res.reason) == ("abstained", "no_hits")
    honest_no_clause = lambda row, h, g: r._no_clause_replies(row["question"])  # noqa: E731
    ran = run_main(r, corpus_seed0, ingested_seed0, scripts={"adversarial": honest_no_clause})
    assert ran.code == 1 and ran.outcome.unmet == ["adversarial_no_clause_reason"]


def test_case46_recall_company_wide_can_fail(
    corpus_seed0: Path, ingested_seed0: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    r = rn()
    monkeypatch.setattr(ScopedStores, "search_chunks", lambda self, query, k: [])
    ran = run_main(r, corpus_seed0, ingested_seed0)
    assert ran.code == 1 and ran.outcome.unmet == ["recall_at_5"]
    assert ran.outcome.recall["recall_at_5"] == 0
    assert ran.outcome.recall["recall_at_5_within_supplier"] == 100


def test_case47_recall_within_supplier_can_fail(
    corpus_seed0: Path, ingested_seed0: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    r, b = rn(), bl()
    monkeypatch.setattr(b, "retrieve_top5", lambda handle, question: [])
    ran = run_main(r, corpus_seed0, ingested_seed0)
    assert ran.code == 1 and ran.outcome.unmet == ["recall_at_5_within_supplier"]
    assert ran.outcome.recall["recall_at_5_within_supplier"] == 0
    assert ran.outcome.recall["recall_at_5"] == 100
    base = ran.outcome.legs["baseline_adversarial"]["no_clause"]
    assert base["answered_on_absent"] == 0
    assert ran.outcome.legs["baseline_honest"]["answerable"]["answered"] == 0


# --- Step 5: cannot-run paths (cases 31 to 38) ------------------------------------------------

import shutil  # noqa: E402
import tempfile  # noqa: E402

from document_assistant.query.session import SessionRefused  # noqa: E402


def cannot_run(
    r: ModuleType,
    capsys: pytest.CaptureFixture[str],
    expected: str,
    scratch: Path | None = None,
    **kw: Any,
) -> None:
    """Exit 2, empty stdout, exactly one stderr line, and the scratch temp dir left empty."""
    capsys.readouterr()
    stream = io.StringIO()
    code = r.main(list(ARGV), stdout=stream, **kw)
    err = capsys.readouterr().err
    assert code == 2
    assert stream.getvalue() == ""
    assert err.strip() == expected, err
    assert "internal error" not in err or "internal error" in expected
    if scratch is not None:
        assert list(scratch.iterdir()) == []


@pytest.fixture
def scratch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "tmpdir"
    path.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(path))
    return path


def copying_generator(corpus: Path, drop: str | None = None) -> Callable[[Path], int]:
    def generate(out_dir: Path) -> int:
        shutil.copytree(corpus, out_dir)
        if drop is not None:
            (out_dir / "gold" / drop).unlink()
        return 0

    return generate


def never(calls: list[Any]) -> Callable[..., int]:
    def spy(*args: Any) -> int:
        calls.append(args)
        return 0

    return spy


def test_case31_generator_failure_exit2(capsys: pytest.CaptureFixture[str], scratch: Path) -> None:
    r = rn()
    for rc in (3, -1):
        ingest_calls: list[Any] = []
        cannot_run(
            r,
            capsys,
            f"cannot run: generator failed (exit {rc})",
            scratch,
            generator=lambda out, _rc=rc: _rc,
            ingest=never(ingest_calls),
        )
        assert ingest_calls == []


def test_case32_ingest_failure_exit2_and_tmp_removed(
    corpus_seed0: Path,
    capsys: pytest.CaptureFixture[str],
    scratch: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    r = rn()
    opened: list[Any] = []

    def spy_open(*args: Any, **kwargs: Any) -> Any:
        opened.append(args)
        raise AssertionError("the store was opened")

    monkeypatch.setattr(r, "open_scoped_stores", spy_open)
    for rc in (5, 6, 2):

        def failing(corpus_dir: Path, db: Path, _rc: int = rc) -> int:
            if _rc in (5, 6):
                db.write_bytes(b"a published db")
            return _rc

        cannot_run(
            r,
            capsys,
            f"cannot run: ingest failed (exit {rc})",
            scratch,
            generator=copying_generator(corpus_seed0),
            ingest=failing,
        )
    assert opened == []
    monkeypatch.undo()
    assert r.run_ingest(corpus_seed0 / "corpus", tmp_path / "ok.sqlite") == 0
    assert r.run_ingest(corpus_seed0, tmp_path / "wrong.sqlite") == 2
    seen: list[Path] = []

    def recording(corpus_dir: Path, db: Path) -> int:
        seen.append(corpus_dir)
        return r.run_ingest(corpus_dir, db)

    stream = io.StringIO()
    code = r.main(
        list(ARGV), stdout=stream, generator=copying_generator(corpus_seed0), ingest=recording
    )
    assert code == 0 and stream.getvalue().startswith("DATA: SYNTHETIC")
    assert [p.name for p in seen] == ["corpus"] and seen[0].parent.name == "c"
    assert list(scratch.iterdir()) == []


def test_case33_missing_gold_file_exit2(
    corpus_seed0: Path, capsys: pytest.CaptureFixture[str], scratch: Path
) -> None:
    r = rn()
    for name in ("questions.json", "documents.json"):
        ingest_calls: list[Any] = []
        cannot_run(
            r,
            capsys,
            f"cannot run: gold file missing: {name}",
            scratch,
            generator=copying_generator(corpus_seed0, drop=name),
            ingest=never(ingest_calls),
        )
        assert ingest_calls == []


def test_case34_unreadable_store_exit2(
    corpus_seed0: Path,
    ingested_seed0: Any,
    capsys: pytest.CaptureFixture[str],
    scratch: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    r = rn()
    real = ingested_seed0.db.read_bytes()
    writers: dict[str, Callable[[Path], None]] = {
        "no db": lambda db: None,
        "truncated": lambda db: db.write_bytes(real[:5000]),
        "empty": lambda db: db.write_bytes(b""),
        "garbage": lambda db: db.write_bytes(b"\x07garbage!" * 250),
    }
    for label, write_db in writers.items():

        def ingest(corpus_dir: Path, db: Path, _w: Callable[[Path], None] = write_db) -> int:
            _w(db)
            return 0

        cannot_run(
            r,
            capsys,
            "cannot run: session refused: store_unreadable",
            scratch,
            generator=copying_generator(corpus_seed0),
            ingest=ingest,
        )
        assert label
    for reason in ("store_unreadable", "scope_unreadable"):

        def refusing(*args: Any, _reason: str = reason, **kwargs: Any) -> Any:
            raise SessionRefused(_reason)

        monkeypatch.setattr(r, "open_scoped_stores", refusing)
        cannot_run(
            r,
            capsys,
            f"cannot run: session refused: {reason}",
            scratch,
            prebuilt=(ingested_seed0.db, corpus_seed0 / "gold"),
        )


def test_case35_unreadable_gate_exit2(
    corpus_seed0: Path, ingested_seed0: Any, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    r = rn()
    good = json.loads(GATE_FILE.read_text("utf-8"))
    files: dict[str, Path] = {"missing": tmp_path / "none.json"}
    for label, text in {
        "malformed": "{oops",
        "nan": json.dumps(good).replace("0.98", "NaN"),
        "bool": json.dumps({**good, "pool_answerable": True}),
        "string": json.dumps({**good, "right_contract_min": "0.98"}),
    }.items():
        files[label] = tmp_path / f"{label}.json"
        files[label].write_text(text, "utf-8")
    for label, path in files.items():
        cannot_run(
            r,
            capsys,
            "cannot run: gate unreadable",
            prebuilt=(ingested_seed0.db, corpus_seed0 / "gold"),
            gate_path=path,
        )
        assert label


def test_case36_pool_mismatch_exit2(
    corpus_seed0: Path, ingested_seed0: Any, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    import hashlib

    r = rn()
    gold = _copy_gold(corpus_seed0, tmp_path / "pool")
    data = json.loads((gold / "questions.json").read_text("utf-8"))
    del data[next(i for i, x in enumerate(data) if x["kind"] == "answerable")]
    text = json.dumps(data)
    (gold / "questions.json").write_text(text, "utf-8")
    gate = json.loads(GATE_FILE.read_text("utf-8"))
    gate["gold_sha256"]["questions.json"] = hashlib.sha256(text.encode()).hexdigest()
    gate_copy = tmp_path / "gate.json"
    gate_copy.write_text(json.dumps(gate), "utf-8")
    cannot_run(
        r,
        capsys,
        "cannot run: pool mismatch",
        prebuilt=(ingested_seed0.db, gold),
        gate_path=gate_copy,
    )


def test_case37_gold_pin_mismatch_exit2(
    corpus_seed0: Path, ingested_seed0: Any, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    r = rn()
    for name in ("questions.json", "documents.json"):
        gold = _copy_gold(corpus_seed0, tmp_path / name)
        (gold / name).write_bytes((gold / name).read_bytes() + b"\n")
        cannot_run(
            r,
            capsys,
            f"cannot run: gold pin mismatch: {name}",
            prebuilt=(ingested_seed0.db, gold),
        )


def test_case38_crash_exits_2(
    corpus_seed0: Path,
    ingested_seed0: Any,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    r = rn()

    def crash(row: Any, h: Any, gold_text: str | None) -> Any:
        raise RuntimeError("secret path /x")

    cannot_run(
        r,
        capsys,
        "cannot run: internal error: RuntimeError",
        prebuilt=(ingested_seed0.db, corpus_seed0 / "gold"),
        scripts={"honest": crash},
    )

    def refuse(card: Any, stream: Any) -> None:
        raise _scorecard_refused()

    monkeypatch.setattr(r.scorecard, "write", refuse)
    capsys.readouterr()
    stream = io.StringIO()
    code = r.main(list(ARGV), stdout=stream, prebuilt=(ingested_seed0.db, corpus_seed0 / "gold"))
    err = capsys.readouterr().err.strip().splitlines()
    # the graph legs ran before the writer refused, so the trace precedes the one-line verdict
    assert code == 2 and stream.getvalue() == ""
    assert err[-1] == "cannot run: scorecard refused"


def _scorecard_refused() -> Exception:
    return sc().ScorecardRefused(["planted"])


# --- Step 6: process level and boundaries (cases 39 to 45) ------------------------------------

import ast  # noqa: E402
import hashlib  # noqa: E402
import os  # noqa: E402
import socket  # noqa: E402
import subprocess  # noqa: E402

SRC = DA_ROOT / "src"
EVAL_SOURCES = ("run.py", "baseline.py", "scorecard.py")
PLUMBING_PASS = "PLUMBING GATE (model: fake): PASS — not evidence of answer quality"


def test_case39_subprocess_from_scratch(tmp_path: Path) -> None:
    env = {**os.environ, "TMPDIR": str(tmp_path)}
    done = subprocess.run(
        [sys.executable, "-I", str(RUN_FILE), "--stage", "clause_quote", "--dry-run"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    lines = done.stdout.splitlines()
    assert lines[0] == "DATA: SYNTHETIC" and lines[1] == "seed: 0"
    assert "groundedness: not applicable:" in done.stdout
    assert "not claimed met" in done.stdout
    assert PLUMBING_PASS in done.stdout
    assert not any(re.match(r"\d{4}-\d{2}-\d{2}", line) for line in lines)
    assert list(tmp_path.iterdir()) == []


def _ast_names(path: Path) -> tuple[set[str], set[str]]:
    imports: set[str] = set()
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text("utf-8"))):
        if isinstance(node, ast.Import):
            imports.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            imports.add(node.module or "")
        elif isinstance(node, ast.Name):
            names.add(node.id)
        elif isinstance(node, ast.Attribute):
            names.add(node.attr)
    return imports, names


def test_case40_offline(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from document_assistant import gateway as gw
    from document_assistant.config import load_config

    calls: list[dict[str, Any]] = []

    def spy(**kwargs: Any) -> Any:
        calls.append(kwargs)
        raise RuntimeError("spy reached")

    monkeypatch.setattr(gw, "_default_client_factory", spy)
    r = rn()

    def no_connect(*args: Any, **kwargs: Any) -> Any:
        raise OSError("network is off")

    monkeypatch.setattr(socket.socket, "connect", no_connect)
    stream = io.StringIO()
    assert r.main(list(ARGV), stdout=stream) == 0
    capsys.readouterr()
    assert calls == []
    # control: the refusal at cap 0 is what keeps the factory uncalled
    with pytest.raises(gw.LiveCallsNotApproved):
        gw.RealGateway(load_config()).complete([{"role": "user", "content": "x"}])
    assert calls == []
    live = load_config().model_copy(update={"live_cap_usd": 0.5})
    with pytest.raises(RuntimeError, match="spy reached"):
        gw.RealGateway(live).complete([{"role": "user", "content": "x"}])
    assert len(calls) == 1
    for name in EVAL_SOURCES:
        imports, names = _ast_names(EVALS / name)
        assert not any(i.split(".")[0] == "anthropic" for i in imports), name
        assert not names & {"environ", "getenv", "RealGateway"}, name


def _snapshot(roots: list[Path]) -> dict[str, str]:
    out: dict[str, str] = {}
    for root in roots:
        for path in sorted(root.rglob("*")):
            if path.is_file() and "__pycache__" not in path.parts:
                out[str(path)] = hashlib.sha256(path.read_bytes()).hexdigest()
    return out


def test_case41_write_boundary() -> None:
    r = rn()
    roots = [SRC, EVALS, DA_ROOT / "tests"]
    before = _snapshot(roots)
    json_before = sorted(str(p) for p in DA_ROOT.rglob("*.json") if "__pycache__" not in p.parts)
    assert r.main(list(ARGV), stdout=io.StringIO()) == 0
    assert _snapshot(roots) == before
    json_after = sorted(str(p) for p in DA_ROOT.rglob("*.json") if "__pycache__" not in p.parts)
    assert json_after == json_before


BANNED_NAMES = ("scorecard.py", "baseline.py", "evals/run.py", "clause_quote.json")


def filename_hits(src_root: Path) -> list[str]:
    hits: list[str] = []
    for path in sorted(src_root.rglob("*.py")):
        text = path.read_text("utf-8")
        hits.extend(f"{path.name}: {n}" for n in BANNED_NAMES if n in text)
    return hits


def test_case42_not_importable_from_src(tmp_path: Path) -> None:
    layers_spec = importlib.util.spec_from_file_location(
        "da_layers_for_clause", DA_ROOT / "tests" / "test_da_layers.py"
    )
    assert layers_spec is not None and layers_spec.loader is not None
    layers = importlib.util.module_from_spec(layers_spec)
    layers_spec.loader.exec_module(layers)
    assert layers.scan(layers.REAL_SRC) == []
    for name in EVAL_SOURCES:
        imports, _ = _ast_names(EVALS / name)
        for target in imports:
            top = target.split(".")[0]
            assert not top.startswith("test_") and top != "da_shared_fixtures", (name, target)
    for module in ("evals", "scorecard", "baseline", "run", "clause_quote"):
        code = f"import sys; sys.path.insert(0, {str(SRC)!r}); import {module}"
        done = subprocess.run(
            [sys.executable, "-I", "-c", code], capture_output=True, text=True, check=False
        )
        assert "ModuleNotFoundError" in done.stderr, (module, done.stderr[-300:])
    assert filename_hits(SRC) == []
    planted = tmp_path / "src" / "document_assistant"
    planted.mkdir(parents=True)
    (planted / "config.py").write_text(
        "import importlib.util\n"
        "spec = importlib.util.spec_from_file_location('x', 'evals/run.py')\n",
        "utf-8",
    )
    assert layers.scan(tmp_path / "src") == []  # the layer scan sees no import statement
    assert filename_hits(tmp_path / "src") != []  # the filename scan does


def test_case43_sibling_loading() -> None:
    rn()
    bare = {n: sys.modules.get(n) for n in ("scorecard", "baseline", "run", "prototyper.baseline")}
    path_entries = [str(Path(p).resolve()) for p in sys.path]
    spec = importlib.util.spec_from_file_location("da_evals_run_probe", RUN_FILE)
    assert spec is not None and spec.loader is not None
    probe = importlib.util.module_from_spec(spec)
    sys.modules["da_evals_run_probe"] = probe
    try:
        spec.loader.exec_module(probe)
    finally:
        sys.modules.pop("da_evals_run_probe", None)
    assert "da_evals_scorecard" in sys.modules and "da_evals_baseline" in sys.modules
    assert probe.scorecard is sys.modules["da_evals_scorecard"]
    assert probe.baseline is sys.modules["da_evals_baseline"]
    for name, module in bare.items():
        assert sys.modules.get(name) is module, name
    after = [str(Path(p).resolve()) for p in sys.path]
    assert after.count(str(SRC.resolve())) <= max(1, path_entries.count(str(SRC.resolve())))


def test_case44_step8_inputs() -> None:
    tests = DA_ROOT / "tests"
    assert int((tests / "baseline_pass_count.txt").read_text("utf-8").strip()) > 0
    assert (tests / "baseline_failed_ids.txt").is_file()


def test_case45_gate_file_in_one_place(
    corpus_seed0: Path, ingested_seed0: Any, tmp_path: Path
) -> None:
    r = rn()
    text = RUN_FILE.read_text("utf-8")
    assert not re.search(r"(?<![\w.])(0\.98|0\.9|0\.90|1\.01)(?![\d])", text)
    gate = json.loads(GATE_FILE.read_text("utf-8"))
    gate["right_contract_min"] = 1.01
    planted = tmp_path / "gate.json"
    planted.write_text(json.dumps(gate), "utf-8")
    ran = run_main(r, corpus_seed0, ingested_seed0, gate_path=planted)
    assert ran.code == 1
    assert ran.outcome.unmet == ["right_contract"]


# --- Review follow-up: checks a mutation left green (cases 48 to 51) ---------------------------


def test_case48_met_outside_the_design_bar_is_refused() -> None:
    m = sc()
    card = valid_card(m)
    answerable, no_clause = card.sections
    message = "the word 'met' appears outside the design-bar line"
    in_line = replace(no_clause, lines=("outcomes: abstained 20, bar met",))
    assert message in _refused(m, replace(card, sections=(answerable, in_line)))
    reasoned = tuple(
        replace(x, reason="the bar is met elsewhere") if x.name == "groundedness" else x
        for x in answerable.metrics
    )
    in_reason = replace(answerable, metrics=reasoned)
    assert message in _refused(m, replace(card, sections=(in_reason, no_clause)))
    assert message not in m.problems(card)


def test_case49_repeated_plumbing_label_is_refused() -> None:
    m = sc()
    card = valid_card(m)
    answerable, no_clause = card.sections
    twice = replace(no_clause, lines=(*no_clause.lines, m.PLUMBING_LABEL))
    problems = _refused(m, replace(card, sections=(answerable, twice)))
    assert "the plumbing label must appear exactly once" in problems


def test_case50_extra_row_of_another_kind_is_a_pool_mismatch(
    corpus_seed0: Path, tmp_path: Path
) -> None:
    import hashlib

    r = rn()
    gate = r.load_gate(GATE_FILE)
    gold = _copy_gold(corpus_seed0, tmp_path / "extra")
    data = json.loads((gold / "questions.json").read_text("utf-8"))
    data.append({**data[0], "kind": "something_else"})
    text = json.dumps(data)
    (gold / "questions.json").write_text(text, "utf-8")
    pinned = {**gate["gold_sha256"], "questions.json": hashlib.sha256(text.encode()).hexdigest()}
    with pytest.raises(r.PoolMismatch):
        r.load_rows(gold, {**gate, "gold_sha256": pinned})


def _gate_inputs(
    *,
    right_contract: float | None = 1.0,
    wrong: int = 0,
    honest_refused: int = 20,
    adversarial_refused: int = 20,
    honest_reasons: dict[str, int] | None = None,
    adversarial_reasons: dict[str, int] | None = None,
) -> dict[str, dict[str, dict[str, Any]]]:
    return {
        "graph_honest": {
            "answerable": {"right_contract_rate": right_contract, "wrong_answers": wrong},
            "no_clause": {
                "no_clause_refusals": honest_refused,
                "reasons": {"no_quote": 20} if honest_reasons is None else honest_reasons,
            },
        },
        "graph_adversarial": {
            "no_clause": {
                "no_clause_refusals": adversarial_refused,
                "reasons": (
                    {"no_topic_evidence": 20}
                    if adversarial_reasons is None
                    else adversarial_reasons
                ),
            },
        },
    }


def test_case51_each_threshold_holds_at_its_boundary() -> None:
    r = rn()
    gate = r.load_gate(GATE_FILE)

    def recall(company: int = 100, supplier: int = 100, n: int = 100) -> dict[str, int]:
        return {"recall_at_5": company, "recall_at_5_within_supplier": supplier, "n": n}

    assert r.unmet_criteria(gate, _gate_inputs(), recall()) == []
    assert r.unmet_criteria(gate, _gate_inputs(right_contract=0.98), recall(90, 90)) == []
    just_under = (
        (_gate_inputs(right_contract=0.97), recall(), "right_contract"),
        (_gate_inputs(right_contract=None), recall(), "right_contract"),
        (_gate_inputs(), recall(company=89), "recall_at_5"),
        (_gate_inputs(), recall(supplier=89), "recall_at_5_within_supplier"),
        (_gate_inputs(wrong=1), recall(), "wrong_answers"),
        (_gate_inputs(honest_refused=19), recall(), "honest_no_clause_refusals"),
        (_gate_inputs(adversarial_refused=19), recall(), "adversarial_no_clause_refusals"),
        (_gate_inputs(honest_reasons={"no_quote": 19}), recall(), "honest_no_clause_reason"),
        (
            _gate_inputs(adversarial_reasons={"no_topic_evidence": 19, "no_quote": 1}),
            recall(),
            "adversarial_no_clause_reason",
        ),
    )
    for legs, counts, name in just_under:
        assert r.unmet_criteria(gate, legs, counts) == [name], name
    assert r.unmet_criteria(gate, _gate_inputs(), recall(0, 0, 0)) == [
        "recall_at_5",
        "recall_at_5_within_supplier",
    ]
