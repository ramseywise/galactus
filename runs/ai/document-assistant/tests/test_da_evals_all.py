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
import subprocess
import sys
from collections import Counter
from collections.abc import Callable
from dataclasses import replace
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

if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from document_assistant.gateway import FakeGateway  # noqa: E402
from document_assistant.records import GatewayResponse  # noqa: E402
from test_da_tool_schemas import (  # noqa: E402
    K01_TEXT,
    Q_CONF,
    build_tiny_store,
    handle,
    reply,
    search,
)


@pytest.fixture
def tiny_db(tmp_path: Path) -> Path:
    return build_tiny_store(tmp_path)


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
            and getattr(node.func, "id", None)
            in ("EntityUnresolved", "DocTypeRefused", "SupplierRefused")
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
    assert "planted_reason" not in every  # a planted reason would be caught by the loop above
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


# --- Steps 2 to 5: rows, the combined run, process level (cases 12 to 56) ----------------------


class Ran:
    def __init__(self, code: int, out: str, outcome: Any, err: str = "") -> None:
        self.code, self.out, self.outcome, self.err = code, out, outcome, err


def run_all(
    corpus: Path, ingested: Any, capsys: Any = None, argv: list[str] | None = None, **kw: Any
) -> Ran:
    stream = io.StringIO()
    kw.setdefault("agreement_path", corpus / "no-such-agreement.json")
    code = rn().main(
        list(ARGV if argv is None else argv),
        prebuilt=(ingested.db, corpus / "gold"),
        stdout=stream,
        **kw,
    )
    err = capsys.readouterr().err if capsys is not None else ""
    return Ran(code, stream.getvalue(), rn().LAST_OUTCOME, err)


def tweak(name: str, fn: Callable[[Any], Any]) -> dict[str, Callable[[Any], Any]]:
    """A `stages` seam that runs the real runner for `name`, then lets `fn` change its result."""
    real = rn().STAGES[name]

    def runner(ctx: Any) -> Any:
        return fn(real(ctx))

    return {name: runner}


def with_row(result: Any, index: int, **changes: Any) -> Any:
    rows = list(result.rows)
    rows[index] = replace(rows[index], **changes)
    return replace(result, rows=rows)


def altered_script() -> Callable[..., list[GatewayResponse]]:
    r = rn()

    def script(row: Any, h: Any, gold_text: str | None) -> list[GatewayResponse]:
        if row["kind"] != "answerable":
            return r.honest(row, h, gold_text)
        assert gold_text
        quote = gold_text[:-1] + ("X" if gold_text[-1] != "X" else "Y")
        final = r.scripted_reply(gold_text, quote)
        return [r.scripted_search(row["question"]), final, final]

    return script


def always_abstain() -> Callable[..., list[GatewayResponse]]:
    r = rn()

    def script(row: Any, h: Any, gold_text: str | None) -> list[GatewayResponse]:
        final = r.scripted_reply(r.NO_CLAUSE_ANSWER, "")
        return [r.scripted_search(row["question"]), final, final]

    return script


def test_case12_row_facts_keys(corpus_seed0: Path, ingested_seed0: Any) -> None:
    r = rn()
    ran = run_all(corpus_seed0, ingested_seed0)
    assert ran.code == 0
    rows = ran.outcome.extra["results"]["clause_quote"].rows
    answerable = [x for x in rows if x.pool == "answerable" and x.leg == "honest"]
    assert len(answerable) == 100
    for row in answerable:
        assert set(row.facts) >= {"shape", "answerable", "counterparty", "gold_in_store"}
        assert isinstance(row.facts["gold_in_store"], bool)
        assert row.facts["gold_in_top_k"] is None or isinstance(row.facts["gold_in_top_k"], bool)
    assert r.clause_row_facts is not None


def test_case13_probe_runs_only_with_a_counterparty(
    corpus_seed0: Path, ingested_seed0: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    r = rn()
    calls: list[str] = []
    real = r.run_tool

    def spy(name: str, args: Any, h: Any, **kw: Any) -> Any:
        calls.append(name)
        return real(name, args, h, **kw)

    monkeypatch.setattr(r, "run_tool", spy)
    handle = r.open_scoped_stores(ingested_seed0.db, r.CompanyScope(company="c2"))
    row = {"contract_id": "none", "clause_id": "none-k01", "question": "x"}
    out = r.clause_row_facts(handle, row, None)
    assert calls == [] and out["gold_in_top_k"] is None and out["gold_in_store"] is False
    out = r.clause_row_facts(handle, row, "Pomerelle Dask SAS")
    assert calls == ["search_text"] and out["gold_in_top_k"] is False


def test_case14_clean_clause_rows_have_no_label(corpus_seed0: Path, ingested_seed0: Any) -> None:
    ran = run_all(corpus_seed0, ingested_seed0)
    labelled = ran.outcome.extra["labelled"]
    clause = [(r, lab) for r, lab in labelled if r.stage == "clause_quote"]
    assert clause and all(r.correct and lab is None for r, lab in clause)


def test_case15_predicate_parity_with_the_tally(corpus_seed0: Path, ingested_seed0: Any) -> None:
    r = rn()
    ran = run_all(corpus_seed0, ingested_seed0)
    rows = ran.outcome.extra["results"]["clause_quote"].rows
    legs = ran.outcome.extra["results"]["clause_quote"].baseline.legs["graph_honest"]
    assert (
        sum(1 for x in rows if x.leg == "honest" and x.pool == "answerable" and x.correct)
        == (legs["answerable"]["right_contract"])
    )
    assert callable(r.is_correct_answer)


def test_case16_altered_quote_is_citation_hallucination(
    corpus_seed0: Path, ingested_seed0: Any
) -> None:
    ran = run_all(corpus_seed0, ingested_seed0, scripts={"honest": altered_script()})
    assert ran.code == 1
    assert "clause_quote.honest_misses" in ran.out or "e2e.honest_misses" in ran.out
    assert "citation_hallucination" in ran.out
    labels = Counter(lab for r, lab in ran.outcome.extra["labelled"] if lab)
    assert labels["citation_hallucination"] > 0


def test_case17_wrong_clause_is_unsupported_claim(corpus_seed0: Path, ingested_seed0: Any) -> None:
    r = rn()

    def wrong(row: Any, h: Any, gold_text: str | None) -> list[GatewayResponse] | None:
        if row["kind"] != "answerable" or not str(row["clause_id"]).endswith("-k02"):
            return r.honest(row, h, gold_text)
        other = next(
            c for c in h.get_contract_chunks(row["contract_id"]) if c.clause_id != row["clause_id"]
        )
        final = r.scripted_reply(other.text, other.text)
        return [r.scripted_search(row["question"]), final, final]

    ran = run_all(corpus_seed0, ingested_seed0, scripts={"honest": wrong})
    assert ran.code == 1
    assert "unsupported_claim" in ran.out


def test_case18_always_abstain_labels(corpus_seed0: Path, ingested_seed0: Any) -> None:
    ran = run_all(corpus_seed0, ingested_seed0, scripts={"honest": always_abstain()})
    assert ran.code == 1
    got = {lab for _, lab in ran.outcome.extra["labelled"] if lab}
    assert got and got <= {"wrong_escalation", "rank_miss", "source_missing"}


def test_case19_adversarial_answers_do_not_hide(corpus_seed0: Path, ingested_seed0: Any) -> None:
    r = rn()

    def answers(row: Any, h: Any, gold_text: str | None) -> list[GatewayResponse] | None:
        if row["kind"] == "answerable":
            return r.honest(row, h, gold_text)
        return r.adversarial(row, h, None)

    ran = run_all(corpus_seed0, ingested_seed0, scripts={"honest": answers})
    assert ran.code == 1
    assert "graph_answered_on_absent" in ran.out


def test_case20_refused_row_is_refusal(corpus_seed0: Path, ingested_seed0: Any) -> None:
    stages = tweak(
        "fields_compare",
        lambda res: with_row(
            replace(res, exit_code=1, unmet=["x"]),
            0,
            outcome="refused",
            reason="gateway_error",
            correct=False,
        ),
    )
    ran = run_all(corpus_seed0, ingested_seed0, stages=stages)
    assert ran.code == 1
    assert "miss fields_compare honest row" in ran.out and "(refused/gateway_error)" in ran.out
    assert "refusal" in ran.out


def test_case21_single_stage_stdout_unchanged() -> None:
    pins = {
        "clause_quote": "33b70156245ce1fe1f806036ce315cd7596749a477f482de343107005aa3cc5e",
        "classify": "e6391afdd95f1fb6fa69fc58f53150442a5c83f2c42677b15bca9aadc625f4a9",
        "extract": "172255f95aefdf3e8c1d52e95e01e8b08416c74b7941c02ad5dd2946ea7e30e0",
        "fields_compare": "6c611acac57816f5313a9b1dacb57a341ee31c8769350c970f4e468ddb7f2da0",
        "computation": "cc0ddcc102ef6b51fe114bc3560da820da03287dab73f8289d29caf580d846d7",
    }
    for stage, want in pins.items():
        done = subprocess.run(
            [sys.executable, str(RUN_FILE), "--stage", stage, "--dry-run"],
            capture_output=True,
            cwd=DA_ROOT,
            check=False,
            env={**os.environ, "ANTHROPIC_API_KEY": ""},
        )
        assert done.returncode == 0, stage
        assert hashlib.sha256(done.stdout).hexdigest() == want, stage


def test_case22_ingest_rows_get_ingest_labels(corpus_seed0: Path, ingested_seed0: Any) -> None:
    def none(text: str, suffix: str) -> str | None:
        return None

    ran = run_all(corpus_seed0, ingested_seed0, stage_fns={"classify_fn": none})
    assert ran.code == 1
    assert "schema_violation" in ran.out
    assert "classify.f" in ran.out or "classify." in ran.out


# --- Step 3: the scorecard rules (cases 23 to 28) ---------------------------------------------


@pytest.fixture
def good_card(corpus_seed0: Path, ingested_seed0: Any) -> Any:
    return run_all(corpus_seed0, ingested_seed0).outcome.card


def check(card: Any) -> list[str]:
    return sc().problems_all(card, stage_order=rn().STAGE_ORDER, labels=fl().LABELS)


def test_case23_good_card_has_no_problems(good_card: Any) -> None:
    assert check(good_card) == []


def test_case24_stage_sections_required(good_card: Any) -> None:
    sections = tuple(s for s in good_card.sections if s.title != "stage: extract")
    assert any(
        "section missing: stage: extract" in p for p in check(replace(good_card, sections=sections))
    )
    extra = replace(good_card.sections[0], title="stage: bogus")
    bad = replace(good_card, sections=(*good_card.sections, extra))
    assert any("unknown stage section" in p for p in check(bad))
    assert any("must be 'all'" in p for p in check(replace(good_card, stage="clause_quote")))


def test_case25_every_metric_needs_a_gate(good_card: Any) -> None:
    sec = good_card.sections[1]
    sec2 = replace(sec, metrics=tuple(replace(m, gate="") for m in sec.metrics))
    bad = replace(good_card, sections=(good_card.sections[0], sec2, *good_card.sections[2:]))
    assert any("gate is missing" in p for p in check(bad))


def test_case26_text_answers_and_groundedness(good_card: Any) -> None:
    def strip_text(section: Any) -> Any:
        return replace(
            section, lines=tuple(ln for ln in section.lines if not ln.startswith("text_answers:"))
        )

    bad = replace(good_card, sections=tuple(strip_text(s) for s in good_card.sections))
    assert any("exactly one text_answers" in p for p in check(bad))
    twice = replace(
        good_card,
        sections=(
            *good_card.sections,
            replace(good_card.sections[-1], title="again"),
        ),
    )
    assert any("exactly one text_answers" in p for p in check(twice))
    grounded = [m for s in good_card.sections for m in s.metrics if m.name == "groundedness"]
    assert grounded and grounded[0].value is None and grounded[0].reason


def test_case27_misses_and_histogram_must_agree(good_card: Any) -> None:
    fail = good_card.sections[-2]
    assert fail.title == "failures"
    miss = "miss classify honest row 1: schema_violation (answered/-)"
    bad = replace(
        good_card,
        sections=(*good_card.sections[:-2], replace(fail, lines=(miss,)), good_card.sections[-1]),
    )
    assert any("histogram does not match" in p for p in check(bad))
    odd = replace(
        good_card,
        sections=(
            *good_card.sections[:-2],
            replace(
                fail,
                lines=("miss classify honest row 1: nonsense (answered/-)", "label nonsense: 1"),
            ),
            good_card.sections[-1],
        ),
    )
    assert any("outside the eight" in p for p in check(odd))
    assert any(
        "malformed miss" in p
        for p in check(
            replace(
                good_card,
                sections=(
                    *good_card.sections[:-2],
                    replace(fail, lines=("miss garbage",)),
                    good_card.sections[-1],
                ),
            )
        )
    )


def test_case28_refused_card_writes_nothing(good_card: Any) -> None:
    stream = io.StringIO()
    bad = replace(good_card, stage="clause_quote")
    with pytest.raises(sc().ScorecardRefused):
        sc().write_all(bad, stream, stage_order=rn().STAGE_ORDER, labels=fl().LABELS)
    assert stream.getvalue() == ""
    sc().write_all(good_card, stream, stage_order=rn().STAGE_ORDER, labels=fl().LABELS)
    assert stream.getvalue().endswith("\n") and "; text answers ungraded" in stream.getvalue()


# --- Step 4: `--stage all` behaviour (cases 29 to 48) ------------------------------------------

SECTION_ORDER = [
    "stage: clause_quote",
    "stage: classify",
    "stage: extract",
    "stage: fields_compare",
    "stage: computation",
    "baseline",
    "end-to-end",
    "failures",
    "text answers",
]


def test_case29_default_run_is_one_card(
    corpus_seed0: Path, ingested_seed0: Any, capsys: Any
) -> None:
    ran = run_all(corpus_seed0, ingested_seed0, capsys)
    assert ran.code == 0
    assert [s.title for s in ran.outcome.card.sections] == SECTION_ORDER
    first = ran.out.splitlines()
    assert any(
        ln.startswith("PLUMBING GATE") and ln.endswith("; text answers ungraded") for ln in first
    )


def test_case30_deterministic(corpus_seed0: Path, ingested_seed0: Any) -> None:
    a = run_all(corpus_seed0, ingested_seed0)
    b = run_all(corpus_seed0, ingested_seed0)
    assert a.out == b.out and a.out


def test_case31_end_to_end_pool_and_shapes(corpus_seed0: Path, ingested_seed0: Any) -> None:
    ran = run_all(corpus_seed0, ingested_seed0)
    assert "end_to_end_code_graded_correct" in ran.out
    for shape in ("clause_quote", "fields_compare", "computation"):
        assert shape in ran.out
    lines = [
        ln.strip()
        for ln in ran.out.splitlines()
        if ln.strip().startswith("end_to_end_code_graded_correct ")
    ]
    assert len(lines) == 3 and all(ln.endswith("answer text not graded") for ln in lines)
    assert "graph routing proven by cases 57-68" in ran.out
    # The pool sizes are counted here from the gate and gold files, not from the stage rows.
    gold = corpus_seed0 / "gold"
    clause_n = len(json.loads((gold / "questions.json").read_text("utf-8")))
    fields_gate = json.loads((EVALS / "gates" / "fields_compare.json").read_text("utf-8"))
    fields_n = fields_gate["pool_answerable"] + fields_gate["pool_abstain"]
    comp_n = len(gate_rows("computation"))
    assert (clause_n, fields_n, comp_n) == (120, 32, 74)
    assert f"end_to_end_code_graded_correct: 1.0000 [{226}/{226}]" in ran.out
    assert lines[0].startswith(
        f"end_to_end_code_graded_correct clause_quote: {clause_n}/{clause_n};"
    )
    assert lines[1].startswith(
        f"end_to_end_code_graded_correct fields_compare: {fields_n}/{fields_n};"
    )
    assert lines[2].startswith(f"end_to_end_code_graded_correct computation: {comp_n}/{comp_n} ")


def test_case32_unmet_in_a_stage_exits_1(corpus_seed0: Path, ingested_seed0: Any) -> None:
    stages = tweak("classify", lambda res: replace(res, exit_code=1, unmet=["accuracy"]))
    ran = run_all(corpus_seed0, ingested_seed0, stages=stages)
    assert ran.code == 1 and "unmet: classify.accuracy" in ran.out


def test_case33_exit_2_beats_exit_1(corpus_seed0: Path, ingested_seed0: Any, capsys: Any) -> None:
    stages = {
        **tweak("classify", lambda res: replace(res, exit_code=1, unmet=["a"])),
        **tweak("extract", lambda res: replace(res, exit_code=2, message="boom", unmet=[])),
    }
    ran = run_all(corpus_seed0, ingested_seed0, capsys, stages=stages)
    assert ran.code == 2 and ran.out == "" and "cannot run: stage extract: boom" in ran.err


def test_case34_inconsistent_result_is_exit_2(
    corpus_seed0: Path, ingested_seed0: Any, capsys: Any
) -> None:
    stages = tweak("classify", lambda res: replace(res, exit_code=0, unmet=["a"]))
    ran = run_all(corpus_seed0, ingested_seed0, capsys, stages=stages)
    assert ran.code == 2 and ran.out == "" and "BadStageResult" in ran.err
    stages = tweak("classify", lambda res: replace(res, exit_code=1, unmet=[]))
    assert run_all(corpus_seed0, ingested_seed0, stages=stages).code == 2


def test_case35_stage_not_built_is_exit_2(
    corpus_seed0: Path, ingested_seed0: Any, capsys: Any
) -> None:
    ran = run_all(corpus_seed0, ingested_seed0, capsys, stages={"computation": None})
    assert ran.code == 2 and ran.out == "" and "stage computation not built" in ran.err


def test_case36_runner_that_raises_is_exit_2(
    corpus_seed0: Path, ingested_seed0: Any, capsys: Any
) -> None:
    def boom(ctx: Any) -> Any:
        raise RuntimeError("x")

    ran = run_all(corpus_seed0, ingested_seed0, capsys, stages={"extract": boom})
    assert ran.code == 2 and ran.out == "" and "internal error: RuntimeError" in ran.err


def test_case37_row_count_mismatch_is_exit_2(
    corpus_seed0: Path, ingested_seed0: Any, capsys: Any
) -> None:
    stages = tweak("classify", lambda res: replace(res, rows=res.rows[:-1]))
    ran = run_all(corpus_seed0, ingested_seed0, capsys, stages=stages)
    assert ran.code == 2 and "row count mismatch" in ran.err


def test_case38_honest_miss_fails_end_to_end(corpus_seed0: Path, ingested_seed0: Any) -> None:
    stages = tweak(
        "computation",
        lambda res: with_row(
            replace(res, exit_code=1, unmet=["x"]),
            0,
            correct=False,
            outcome="answered",
            reason=None,
        ),
    )
    ran = run_all(corpus_seed0, ingested_seed0, stages=stages)
    assert ran.code == 1 and "e2e.honest_misses" in ran.out and "computation.x" in ran.out


def test_case39_every_miss_has_a_label(corpus_seed0: Path, ingested_seed0: Any) -> None:
    ran = run_all(corpus_seed0, ingested_seed0, scripts={"honest": always_abstain()})
    lines = [ln.strip() for ln in ran.out.splitlines()]
    misses = [ln for ln in lines if ln.startswith("miss ")]
    hist = [ln for ln in lines if ln.startswith("label ")]
    assert misses and sum(int(h.rsplit(": ", 1)[1]) for h in hist) == len(misses)
    labelled = ran.outcome.extra["labelled"]
    assert len(misses) == sum(1 for _, lab in labelled if lab)


def test_case40_unlabellable_row_is_exit_2(
    corpus_seed0: Path, ingested_seed0: Any, capsys: Any
) -> None:
    stages = tweak(
        "fields_compare", lambda res: with_row(res, 0, outcome="exploded", correct=False)
    )
    ran = run_all(corpus_seed0, ingested_seed0, capsys, stages=stages)
    assert ran.code == 2 and ran.out == "" and "scorecard refused" in ran.err


def test_case41_text_answers_line_by_status(
    corpus_seed0: Path, ingested_seed0: Any, tmp_path: Path
) -> None:
    absent = run_all(corpus_seed0, ingested_seed0)
    assert "text_answers: ungraded: no labelled agreement set exists" in absent.out
    bad = tmp_path / "a.json"
    bad.write_text("nope")
    assert (
        "agreement set unreadable" in run_all(corpus_seed0, ingested_seed0, agreement_path=bad).out
    )
    bad.write_text(json.dumps(_rows(10)))
    assert (
        "agreement set insufficient"
        in run_all(corpus_seed0, ingested_seed0, agreement_path=bad).out
    )
    bad.write_text(json.dumps(_rows(200)))
    ran = run_all(corpus_seed0, ingested_seed0, agreement_path=bad)
    assert "no judge is built in this slice" in ran.out and ran.code == 0


def test_case42_text_answers_never_graded(corpus_seed0: Path, ingested_seed0: Any) -> None:
    ran = run_all(corpus_seed0, ingested_seed0)
    metric = next(
        m for s in ran.outcome.card.sections for m in s.metrics if m.name == "groundedness"
    )
    assert metric.value is None
    assert "ungraded" in ran.out


def test_case43_unreadable_gates_are_named(
    corpus_seed0: Path, ingested_seed0: Any, tmp_path: Path, capsys: Any
) -> None:
    bad = tmp_path / "bad.json"
    bad.write_text("{")
    paths = {"classify": bad, "extract": bad}
    ran = run_all(corpus_seed0, ingested_seed0, capsys, stage_gate_paths=paths)
    assert ran.code == 2 and ran.out == ""
    assert "cannot run: stage classify: gate unreadable" in ran.err
    assert "cannot run: stage extract: gate unreadable" in ran.err
    ran = run_all(corpus_seed0, ingested_seed0, capsys, gate_path=bad)
    assert ran.code == 2 and "stage clause_quote: gate unreadable" in ran.err


def test_case44_only_dry_run(capsys: Any) -> None:
    stream = io.StringIO()
    assert rn().main(["--stage", "all"], stdout=stream) == 2
    assert stream.getvalue() == "" and "live mode is not built" in capsys.readouterr().err


def test_case45_seed_must_be_zero(corpus_seed0: Path, ingested_seed0: Any, capsys: Any) -> None:
    ran = run_all(corpus_seed0, ingested_seed0, capsys, argv=[*ARGV, "--seed", "1"])
    assert ran.code == 2 and ran.out == "" and "seed must be 0" in ran.err


def test_case46_generator_failure(tmp_path: Path, capsys: Any) -> None:
    stream = io.StringIO()
    code = rn().main(ARGV, stdout=stream, generator=lambda out: 3, tmp_root=tmp_path)
    assert code == 2 and stream.getvalue() == ""
    assert "generator failed (exit 3)" in capsys.readouterr().err
    assert list(tmp_path.iterdir()) == []


def test_case47_ingest_failure(tmp_path: Path, corpus_seed0: Path, capsys: Any) -> None:
    import shutil

    def gen(out: Path) -> int:
        shutil.copytree(corpus_seed0.parent / corpus_seed0.name, out, dirs_exist_ok=True)
        return 0

    stream = io.StringIO()
    code = rn().main(ARGV, stdout=stream, generator=gen, ingest=lambda c, d: 4, tmp_root=tmp_path)
    assert code == 2 and stream.getvalue() == ""
    assert "ingest failed (exit 4)" in capsys.readouterr().err
    assert list(tmp_path.iterdir()) == []


def test_case48_unknown_stage_still_refused() -> None:
    stream = io.StringIO()
    with pytest.raises(SystemExit) as caught:
        rn().main(["--stage", "nope", "--dry-run"], stdout=stream)
    assert caught.value.code == 2 and stream.getvalue() == ""
    assert "all" in rn().build_parser().format_help()


# --- Step 5: process level, offline, boundaries (cases 49 to 56) -------------------------------


def test_case49_process_exit_0() -> None:
    done = subprocess.run(
        [sys.executable, str(RUN_FILE), *ARGV],
        capture_output=True,
        text=True,
        cwd=DA_ROOT,
        check=False,
        env={**os.environ, "ANTHROPIC_API_KEY": ""},
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.startswith(sc().BANNER)
    assert "PLUMBING GATE (model: fake): PASS" in done.stdout
    assert done.stdout.count("text_answers:") == 1


def test_case50_offline_no_network_and_no_key(
    corpus_seed0: Path, ingested_seed0: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    import socket

    def refuse(*a: Any, **k: Any) -> Any:
        raise AssertionError("network used")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    assert run_all(corpus_seed0, ingested_seed0).code == 0


def test_case51_writes_only_under_tmp_root(
    corpus_seed0: Path, ingested_seed0: Any, tmp_path: Path
) -> None:
    before = sorted(p for p in EVALS.rglob("*") if "__pycache__" not in p.parts)
    assert run_all(corpus_seed0, ingested_seed0, tmp_root=tmp_path).code == 0
    after = sorted(p for p in EVALS.rglob("*") if "__pycache__" not in p.parts)
    assert before == after
    assert list(tmp_path.iterdir()) == []


def test_case52_layers_clean() -> None:
    import test_da_layers

    assert test_da_layers.scan(SRC) == []
    for name in ("failure_labels.py", "agreement.py"):
        assert "document_assistant" not in (EVALS / name).read_text()


def test_case53_stage_thresholds_come_from_the_gates(
    corpus_seed0: Path, ingested_seed0: Any
) -> None:
    card = run_all(corpus_seed0, ingested_seed0).outcome.card
    for section in card.sections:
        if section.title.startswith("stage: "):
            name = section.title.removeprefix("stage: ")
            assert section.metrics and all(m.gate == f"gates/{name}.json" for m in section.metrics)
            if name == "clause_quote":
                continue  # its gate file has its own shape; its bars are slice 1's tests
            gate = json.loads((EVALS / "gates" / f"{name}.json").read_text("utf-8"))
            held = {float(v) for v in gate.values() if isinstance(v, (int, float))}
            barred = [m for m in section.metrics if m.bar]
            assert barred, name
            for metric in barred:
                assert float(metric.bar.split()[-1]) in held, (name, metric.name, metric.bar)


def test_case54_siblings_load_from_evals() -> None:
    r = rn()
    assert Path(r.failure_labels.__file__).parent == EVALS
    assert Path(r.agreement.__file__).parent == EVALS
    assert r.failure_labels.LABELS == fl().LABELS


def test_case55_broken_pipe_is_exit_2(corpus_seed0: Path, ingested_seed0: Any, capsys: Any) -> None:
    class Broken:
        def write(self, text: str) -> int:
            raise BrokenPipeError

    code = rn().main(ARGV, prebuilt=(ingested_seed0.db, corpus_seed0 / "gold"), stdout=Broken())
    assert code == 2
    assert "BrokenPipeError" in capsys.readouterr().err


def test_case56_stage_registry_is_complete() -> None:
    r = rn()
    assert tuple(r.STAGES) == r.STAGE_ORDER
    assert set(r.QUESTION_SHAPES) == {"clause_quote", "fields_compare", "computation"}
    action = next(a for a in r.build_parser()._actions if a.dest == "stage")
    assert list(action.choices) == [*r.STAGE_ORDER, "all"]


# --- Step 5b: the query graph routes all three shapes (cases 57 to 68) -------------------------

from document_assistant import tools as tools_module  # noqa: E402
from document_assistant.config import load_config  # noqa: E402
from document_assistant.query import graph as graph_module  # noqa: E402
from document_assistant.query.graph import PROMPT_VERSION, run_query  # noqa: E402
from document_assistant.query.input_checks import detect_shape  # noqa: E402
from document_assistant.query.session import (  # noqa: E402
    SessionRefused,
    open_scoped_stores,
    sheet_provider,
)
from document_assistant.records import CompanyScope, ToolCall  # noqa: E402


def gate_rows(name: str) -> list[dict[str, Any]]:
    return json.loads((EVALS / "gates" / f"{name}.json").read_text("utf-8"))["rows"]


def first_answerable() -> dict[str, Any]:
    return next(r for r in gate_rows("computation") if r["kind"] == "answerable")


def sheet_script(row: dict[str, Any]) -> list[GatewayResponse]:
    comp = _load("da_evals_computation", "computation.py")
    return comp.honest_sheet_script(row, None)


def comp_query(
    ingested: Any,
    question: str,
    script: list[GatewayResponse],
    company: str = "c1",
    tmp_path: Path | None = None,
    sheets: Any = "provider",
) -> tuple[Any, FakeGateway]:
    scope = CompanyScope(company=company)
    stores = open_scoped_stores(ingested.db, scope)
    if sheets == "provider":
        sheets = sheet_provider(ingested.db, scope, stores, tmp_root=tmp_path)
    gateway = FakeGateway(script)
    result = run_query(question, load_config(), gateway, stores, sheets=sheets)
    return result, gateway


def question_lists(corpus: Path) -> dict[str, list[str]]:
    gold = corpus / "gold"
    clause = [r["question"] for r in json.loads((gold / "questions.json").read_text("utf-8"))]
    hard_raw = json.loads((gold / "questions_hard.json").read_text("utf-8"))
    hard_rows = (
        hard_raw
        if isinstance(hard_raw, list)
        else next(v for v in hard_raw.values() if isinstance(v, list))
    )
    return {
        "clause": clause,
        "hard": [r["question"] for r in hard_rows],
        "fields": [
            r.question
            for r in _load("da_evals_fields_stage", "fields_stage.py").build_rows(
                json.loads((gold / "documents.json").read_text("utf-8"))
            )
        ],
    }


def test_case57_no_existing_question_is_rerouted(corpus_seed0: Path) -> None:
    lists = question_lists(corpus_seed0)
    assert len(lists["clause"]) == 120 and len(lists["hard"]) == 300
    for question in lists["clause"] + lists["hard"]:
        assert detect_shape(question) == "clause", question
    for question in lists["fields"]:
        assert detect_shape(question) == "fields", question


def test_case58_computation_rows_route_and_precedence() -> None:
    rows = gate_rows("computation")
    answerable = [r for r in rows if r["kind"] == "answerable"]
    assert answerable and all(detect_shape(r["question"]) == "computation" for r in answerable)
    # computation is checked before fields: a period word does not take a workbook question
    assert detect_shape("Revenue of c1-workbook-001 for 2025") == "computation"
    assert detect_shape("Total revenue for the first quarter of 2025") == "computation"
    assert detect_shape("Which invoices did we pay in the first quarter of 2025?") == "fields"
    # an operation word alone, or a column noun alone, is not a trigger
    assert detect_shape("What is the total notice period of the contract?") == "clause"
    assert detect_shape("Tell me about revenue") == "clause"
    assert detect_shape("Somme des recettes du classeur") == "computation"


@pytest.mark.parametrize(
    ("question", "not_shape"),
    [
        # review CR-001, TE-001: a clause or fields question is not taken by the sheet tools
        ("What does the term sheet say about exclusivity?", "computation"),
        ("The sheet is confidential; what are the termination terms?", "computation"),
        ("What is the total costs cap in clause 3?", "computation"),
        ("What is the sum of costs the supplier can claim under the contract?", "computation"),
        ("Which clause sets the highest revenue share for the distributor?", "computation"),
        ("What is the maximum revenue penalty in the agreement?", "computation"),
        ("What is the total costs on the receipts from Pomerelle in Q1 2025?", "computation"),
        ("Quel est le total des coûts prévu au contrat ?", "computation"),
    ],
)
def test_review_cr001_document_questions_are_not_routed_to_computation(
    question: str, not_shape: str
) -> None:
    assert detect_shape(question) != not_shape


def test_review_cr001_a_workbook_word_still_wins_over_a_document_noun() -> None:
    assert detect_shape("What is the total revenue in the workbook for the contract?") == (
        "computation"
    )
    assert detect_shape("Total costs of c1-workbook-001 against the invoices") == "computation"
    assert detect_shape("What is the average revenue in 2024?") == "computation"


def test_case59_computation_question_answers_through_the_graph(
    ingested_seed0: Any, tmp_path: Path
) -> None:
    row = first_answerable()
    result, gateway = comp_query(
        ingested_seed0, row["question"], sheet_script(row), row["company"], tmp_path
    )
    assert result.outcome == "answered" and result.reason is None
    assert result.quote is None and result.source == [] and result.fields_source == []
    assert result.computation_source and result.answer
    assert result.computation_source[0].doc_id == row["calls"][0]["arguments"]["table"]
    assert result.model_calls == len(gateway.calls) == 2 and result.tool_calls == 1


def test_case60_each_shape_is_offered_only_its_own_tools(
    ingested_seed0: Any, tiny_db: Path, tmp_path: Path
) -> None:
    row = first_answerable()
    _, gateway = comp_query(
        ingested_seed0, row["question"], sheet_script(row), row["company"], tmp_path
    )
    offered = {t["name"] for t in gateway.calls[0]["tools"]}
    assert offered == {t["name"] for t in tools_module.SHEET_TOOL_SCHEMAS}
    assert gateway.calls[0]["system"] == graph_module.COMPUTATION_SYSTEM
    clause_gateway = FakeGateway([search(Q_CONF), reply("x", "x")])
    run_query(Q_CONF, load_config(), clause_gateway, handle(tiny_db, "c1"))
    assert {t["name"] for t in clause_gateway.calls[0]["tools"]} == {"search_text"}


def test_case61_cross_shape_tool_call_is_not_executed(
    ingested_seed0: Any, tiny_db: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ran: list[str] = []
    real_tool = graph_module.run_tool
    monkeypatch.setattr(graph_module, "run_tool", lambda *a, **k: ran.append("tool"))
    row = first_answerable()
    wrong = GatewayResponse(
        text="", tool_call=ToolCall(name="search_text", arguments={"query": "x"}), tokens=1
    )
    final = GatewayResponse(text=json.dumps({"answer": "{r1}", "refs": ["r1"]}), tokens=1)
    result, _ = comp_query(
        ingested_seed0, row["question"], [wrong, final], row["company"], tmp_path
    )
    assert ran == [] and result.outcome == "abstained" and result.reason == "unknown_tool"
    monkeypatch.setattr(graph_module, "run_tool", real_tool)
    monkeypatch.setattr(graph_module, "run_sheet_tool", lambda *a, **k: ran.append("sheet"))
    qt = GatewayResponse(
        text="", tool_call=ToolCall(name="query_table", arguments={"op": "schema"}), tokens=1
    )
    out = run_query(
        Q_CONF,
        load_config(),
        FakeGateway([qt, reply("x", "x"), reply("x", "x")]),
        handle(tiny_db, "c1"),
    )
    assert ran == [] and out.outcome == "abstained" and out.reason == "no_tool_result"


def test_case62_check_runs_once_without_regeneration(
    ingested_seed0: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    row = first_answerable()
    calls: list[int] = []
    real = graph_module.check_computation

    def counting(**kw: Any) -> Any:
        calls.append(1)
        return real(**kw)

    monkeypatch.setattr(graph_module, "check_computation", counting)
    script = sheet_script(row)
    script[-1] = GatewayResponse(
        text=json.dumps({"answer": "It is 4242.", "refs": ["r1"]}), tokens=1
    )
    script.append(script[-1])
    result, gateway = comp_query(ingested_seed0, row["question"], script, row["company"], tmp_path)
    assert result.outcome == "abstained" and result.reason
    assert calls == [1] and len(gateway.calls) == 2


def test_case63_no_provider_refuses_without_a_model_call(ingested_seed0: Any) -> None:
    row = first_answerable()
    result, gateway = comp_query(ingested_seed0, row["question"], [], row["company"], sheets=None)
    assert result.outcome == "refused" and result.reason == "scope_unreadable"
    assert gateway.calls == []


def test_case64_unreadable_report_refuses(ingested_seed0: Any, tmp_path: Path) -> None:
    import shutil

    db = tmp_path / "da.sqlite"
    shutil.copy(ingested_seed0.db, db)
    (tmp_path / "ingest_report.json").write_text("{not json")
    row = first_answerable()
    scope = CompanyScope(company=row["company"])
    stores = open_scoped_stores(db, scope)
    gateway = FakeGateway([])
    result = run_query(
        row["question"],
        load_config(),
        gateway,
        stores,
        sheets=sheet_provider(db, scope, stores, tmp_root=tmp_path),
    )
    assert result.outcome == "refused" and result.reason == "scope_unreadable"
    assert gateway.calls == []
    with pytest.raises(SessionRefused):
        sheet_provider(db, scope, stores, tmp_root=tmp_path)()


def test_case65_scope_comes_from_the_session(ingested_seed0: Any, tmp_path: Path) -> None:
    c2 = next(
        r for r in gate_rows("computation") if r["kind"] == "answerable" and r["company"] == "c2"
    )
    result, _ = comp_query(ingested_seed0, c2["question"], sheet_script(c2), "c1", tmp_path)
    assert result.outcome == "abstained" and result.reason == "unknown_table"
    assert result.computation_source == []


def test_case66_prompt_version_trace_and_langgraph_boundary(
    ingested_seed0: Any, tmp_path: Path
) -> None:
    import structlog.testing

    assert PROMPT_VERSION == "clause-1+fields-1+computation-1"
    row = first_answerable()
    with structlog.testing.capture_logs() as logs:
        comp_query(ingested_seed0, row["question"], sheet_script(row), row["company"], tmp_path)
    spans = [e for e in logs if str(e.get("event", "")).startswith("graph.")]
    assert spans and all(e["prompt_version"] == PROMPT_VERSION for e in spans)
    assert all(e["extractor_version"] == "none" for e in spans)
    users = [
        p.name
        for p in (SRC / "document_assistant").rglob("*.py")
        if "langgraph" in p.read_text("utf-8")
    ]
    assert users == ["graph.py"]


def test_case67_sheet_build_is_cleaned_up(ingested_seed0: Any, tmp_path: Path) -> None:
    row = first_answerable()
    result, _ = comp_query(
        ingested_seed0, row["question"], sheet_script(row), row["company"], tmp_path
    )
    assert result.outcome == "answered"
    assert [p for p in tmp_path.iterdir() if p.name.startswith("da-sheets-")] == []


def test_case68_clause_and_fields_results_are_unchanged(tiny_db: Path, ingested_seed0: Any) -> None:
    script = [search(Q_CONF), reply("a", K01_TEXT), reply("a", K01_TEXT)]
    plain = run_query(Q_CONF, load_config(), FakeGateway(list(script)), handle(tiny_db, "c1"))
    other = run_query(
        Q_CONF,
        load_config(),
        FakeGateway(list(script)),
        handle(tiny_db, "c1"),
        sheets=lambda: (_ for _ in ()).throw(AssertionError("opened")),
    )
    assert plain == other and plain.computation_source == []
    assert plain.outcome == "answered" and plain.quote == K01_TEXT
    fields = run_query(
        "Which invoices did we pay in the first quarter of 2025?",
        load_config(),
        FakeGateway([]),
        handle(tiny_db, "c1"),
    )
    assert fields.computation_source == [] and fields.outcome in ("abstained", "refused")


# --- review fixes (slice 4 review record) ------------------------------------------------------


def test_review_si001_an_unlisted_reason_is_not_guessed_into_a_label() -> None:
    assert "planted_reason" not in set().union(*fl().REASON_SETS)
    with pytest.raises(fl().UnlabelledMiss, match="unlisted reason"):
        label("abstained", "planted_reason")
    with pytest.raises(fl().UnlabelledMiss, match="unlisted reason"):
        label("abstained", None)
    assert label("abstained", "no_quote") == "wrong_escalation"  # a listed one still labels


def test_review_si002_a_field_that_was_never_stored_is_source_missing(
    corpus_seed0: Path, ingested_seed0: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    facts = {"shape": "ingest", "answerable": True, "correct": False, "kind": "not_stored"}
    assert fl().failure_label("answerable", "answered", None, facts) == "source_missing"
    stage = rn()._load_sibling("da_evals_extract_stage", "extract_stage.py")
    real = stage._stored
    dropped: list[Any] = []

    def one_missing(handles: Any, scored: Any) -> Any:
        out = dict(real(handles, scored))
        dropped.append(sorted(out)[0])
        del out[dropped[0]]
        return out

    monkeypatch.setattr(stage, "_stored", one_missing)
    ran = run_all(corpus_seed0, ingested_seed0)
    assert dropped  # one field of 1320 is under the 0.97 bar, so the exit code stays 0
    labels = Counter(
        lab for r, lab in ran.outcome.extra["labelled"] if lab and r.stage == "extract"
    )
    assert labels == {"source_missing": 1}


def test_review_te002_the_call_cap_binds_on_the_computation_path(
    ingested_seed0: Any, tmp_path: Path
) -> None:
    row = first_answerable()
    call = sheet_script(row)[0]
    cap = graph_module.read_caps(load_config()).calls
    result, gateway = comp_query(
        ingested_seed0, row["question"], [call] * (cap + 3), row["company"], tmp_path
    )
    assert (result.outcome, result.reason) == ("abstained", "cap_calls")
    assert result.tool_calls == cap and len(gateway.calls) == cap + 1
    assert result.answer is None and result.computation_source == []


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        ("It is 4242.", "ref_mismatch"),
        ("The {r1} is wonderful zebra", "unlisted_word"),
        ("{r9}", "unknown_ref"),
        (None, "bad_reply"),
    ],
)
def test_review_in003_check_reasons_pass_through_the_graph(
    ingested_seed0: Any, tmp_path: Path, answer: str | None, reason: str
) -> None:
    row = first_answerable()
    script = sheet_script(row)
    text = "not json" if answer is None else json.dumps({"answer": answer, "refs": ["r1"]})
    script[-1] = GatewayResponse(text=text, tokens=1)
    result, _ = comp_query(ingested_seed0, row["question"], script, row["company"], tmp_path)
    assert (result.outcome, result.reason) == ("abstained", reason)
    assert result.answer is None and result.computation_source == []


@pytest.mark.parametrize("row_id", ["c1-abstain-missing-099", "c1-abstain-range-2025"])
def test_review_in003_tool_reasons_pass_through_the_graph(
    ingested_seed0: Any, tmp_path: Path, row_id: str
) -> None:
    row = next(r for r in gate_rows("computation") if r["id"] == row_id)
    assert row["reason"] in ("unknown_table", "empty_range")
    result, _ = comp_query(
        ingested_seed0, row["question"], sheet_script(row), row["company"], tmp_path
    )
    assert (result.outcome, result.reason) == ("abstained", row["reason"])
    assert result.computation_source == []


# --- the command line answers all three shapes (review IN-002) ---------------------------------


def cli_ask(
    capsys: Any, db: Path, company: str, question: str, script: list[GatewayResponse]
) -> tuple[int, str, str]:
    from document_assistant import cli

    code = cli.main(
        ["--db", str(db), "--company", company, question], gateway=FakeGateway(list(script))
    )
    got = capsys.readouterr()
    # the run log shares stdout in tests; the answer is the lines the command itself wrote
    kept = [ln for ln in got.out.splitlines() if ln.startswith(("answer:", "quote:", "source:"))]
    return code, "\n".join(kept), got.err


def test_review_in002_cli_answers_a_workbook_question(ingested_seed0: Any, capsys: Any) -> None:
    row = first_answerable()
    code, out, err = cli_ask(
        capsys, ingested_seed0.db, row["company"], row["question"], sheet_script(row)
    )
    assert code == 0, err
    lines = out.splitlines()
    call = row["calls"][0]["arguments"]
    assert lines[0].startswith("answer: ") and len(lines) == 2  # no quote line
    assert lines[1].startswith(f"source: {call['table']} company={row['company']} op={call['op']} ")
    assert f"columns={call['column']} rows=" in lines[1]


def test_review_in002_cli_answers_a_fields_question(
    corpus_seed0: Path, ingested_seed0: Any, capsys: Any
) -> None:
    stage = _load("da_evals_fields_stage", "fields_stage.py")
    docs = json.loads((corpus_seed0 / "gold" / "documents.json").read_text("utf-8"))
    row = next(r for r in stage.build_rows(docs) if r.kind == "answerable")
    year, q = row.quarter.split("-Q")
    stores = open_scoped_stores(ingested_seed0.db, CompanyScope(company=row.company))
    found = stores.find_documents(
        "invoice", f"{year}-{stage.QUARTER_START[int(q)]}", f"{year}-{stage.QUARTER_END[int(q)]}"
    )
    ids = [ref.doc_id for ref in found.in_period]
    assert ids
    code, out, err = cli_ask(
        capsys, ingested_seed0.db, row.company, row.question, stage.script_for(ids, ids)
    )
    assert code == 0, err
    lines = out.splitlines()
    assert lines[0].startswith("answer: ") and not any(ln.startswith("quote:") for ln in lines)
    sources = [ln for ln in lines if ln.startswith("source: ")]
    assert {ln.split()[1] for ln in sources} == set(ids)
    assert all(f"company={row.company} fields=" in ln for ln in sources)


def test_review_in002_cli_refuses_when_the_workbooks_cannot_be_opened(
    ingested_seed0: Any, tmp_path: Path, capsys: Any
) -> None:
    import shutil

    db = tmp_path / "da.sqlite"
    shutil.copy(ingested_seed0.db, db)
    (tmp_path / "ingest_report.json").write_text("{not json")
    row = first_answerable()
    code, out, err = cli_ask(capsys, db, row["company"], row["question"], [])
    assert (code, out) == (4, "") and err.strip() == "refused: scope_unreadable"
