"""Slice 3, Step 3: `check_computation`, its word lists and the coverage note."""

from __future__ import annotations

import ast
import dataclasses
import hashlib
import importlib.util
import io
import json
import os
import re
import shutil
import sqlite3
import sys
import unicodedata
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from document_assistant import gateway as gateway_module
from document_assistant.ingest.sheets import SheetsUnreadable, parse_workbook
from document_assistant.query import output_checks as oc
from document_assistant.query.output_checks import (
    COMPUTATION_PROSE_ALLOWED,
    COMPUTATION_REASONS,
    DERIVED_WORDS,
    NUMBER_WORDS,
    OP_WORDS,
    ORDINAL_WORDS,
    PERIOD_WORDS,
    SIGN_WORDS,
    check_computation,
    scan_prose_denylists,
)
from document_assistant.records import GatewayResponse, ToolCall
from document_assistant.tools import ComputeSource, SheetResult

pytestmark = pytest.mark.usefixtures("_offline")
pytest_plugins = ["da_shared_fixtures"]

FRAGMENT = "70971681 minor units [sum revenue_minor, c1-workbook-001, 12 rows, 2024-01 to 2024-12]"
HONEST = "Here is the figure: {r1}."


def fold(word: str) -> str:
    plain = "".join(c for c in unicodedata.normalize("NFKD", word) if not unicodedata.combining(c))
    return plain.casefold().strip(".")


def compute_result(
    ref: str = "r1",
    *,
    value: str = "70971681",
    op: str = "sum",
    columns: tuple[str, ...] = ("revenue_minor",),
    period: str | None = None,
    doc_id: str = "c1-workbook-001",
    coverage: tuple[Any, tuple[str, ...]] = (0, ()),
    stored: tuple[str, ...] = (),
) -> SheetResult:
    src = ComputeSource("c1", doc_id, op, columns, 12, "2024-01", "2024-12", value, period)
    return SheetResult("compute", "ok", ref, value, src, "", coverage, stored)


def schema_result() -> SheetResult:
    return SheetResult("query_table", "ok", None, "c1-workbook-001: 12 rows")


def rows_result() -> SheetResult:
    return SheetResult("query_table", "ok", None, "2024-01,1,2,3")


def error_result(reason: str = "unknown_table") -> SheetResult:
    return SheetResult("compute", "error", None, reason, None, "no such table")


def reply(answer: str, refs: list[str] | None = None) -> str:
    if refs is None:
        refs = re.findall(r"\{(r\d+)\}", answer)
    return json.dumps({"answer": answer, "refs": refs})


def check(answer: str, results: list[SheetResult] | None = None, refs: list[str] | None = None):
    return check_computation(reply_text=reply(answer, refs), results=results or [compute_result()])


def with_word(word: str) -> str:
    return f"Here is the figure {word}: {{r1}}."


def expected(word: str, list_reason: str) -> str:
    return "model_figure" if fold(word) in NUMBER_WORDS else list_reason


def reason_of(answer: str, **kw: Any) -> str | None:
    return check(answer, **kw).reason


def test_case01_correct_reply_passes() -> None:
    verdict = check(HONEST)
    assert verdict.ok and verdict.reason is None
    assert FRAGMENT in verdict.answer_text
    assert verdict.answer_text.startswith("Here is the figure: ")


def test_case02_no_results() -> None:
    assert check_computation(reply_text=reply(HONEST), results=[]).reason == "no_tool_result"


def test_case03_no_figure_result() -> None:
    for results in (
        [schema_result()],
        [schema_result(), rows_result()],
        [error_result(), error_result("empty_range")],
    ):
        assert check_computation(reply_text=reply(HONEST), results=results).reason == (
            "no_figure_result"
        )


def test_case04_bad_reply() -> None:
    for text in ("not json", "[]", '{"answer": "x"}', '{"answer": 1, "refs": []}', "null"):
        assert check_computation(reply_text=text, results=[compute_result()]).reason == "bad_reply"
    bad_refs = json.dumps({"answer": HONEST, "refs": [1]})
    assert check_computation(reply_text=bad_refs, results=[compute_result()]).reason == "bad_reply"


def test_case05_empty_answer() -> None:
    assert reason_of("") == "empty_answer"
    assert reason_of("  \n ") == "empty_answer"


def test_case06_no_refs_and_malformed() -> None:
    assert check("Here is the figure.", refs=[]).reason == "no_refs"
    assert check("Here is {r1} {unclosed", refs=["r1"]).reason == "malformed_placeholder"


def test_case07_unknown_ref() -> None:
    assert reason_of("Here is {r9}.", refs=["r9"]) == "unknown_ref"
    results = [compute_result("r1"), rows_result()]
    assert check("Here is {r2}.", results, refs=["r2"]).reason == "unknown_ref"
    assert check("Here is {r1}.", [schema_result(), compute_result("r1")]).ok


def test_case08_ref_mismatch() -> None:
    results = [compute_result("r1"), compute_result("r2")]
    assert check("Here is {r2}.", results, refs=["r1"]).reason == "ref_mismatch"


def test_case09_model_writes_a_figure() -> None:
    assert scan_prose_denylists("Revenue was 70971681.") == "model_figure"
    assert reason_of("Here is the figure 70971681: {r1}.") == "model_figure"


def test_case10_digit_inside_a_word() -> None:
    assert scan_prose_denylists("Q1 revenue") == "model_figure"
    assert reason_of("Here is the Q1 figure {r1}.") == "model_figure"


def test_case11_no_exemptions_for_periods() -> None:
    assert reason_of("Here is the figure in 2024 {r1}.") == "model_figure"
    assert reason_of("Here is the figure in 2024-11 {r1}.") == "model_figure"


def test_case12_currency_symbols() -> None:
    for symbol in "€$£¥₹%":
        assert reason_of(f"Here is {symbol} {{r1}}.") == "model_figure"
    every = [chr(c) for c in range(sys.maxunicode + 1) if unicodedata.category(chr(c)) == "Sc"]
    assert len(every) > 20
    for char in every:
        assert scan_prose_denylists(f"see {char}") == "model_figure", hex(ord(char))


def test_case13_number_words_and_unicode_numerics() -> None:
    assert {"one", "percent", "half", "sept"} <= NUMBER_WORDS
    for word in ("two", "hundred", "million", "Dozen", "percent", "half", "one"):
        assert reason_of(with_word(word)) == "model_figure", word
    for char in "５٣²½Ⅳ":
        assert reason_of(f"Here is the figure {char}: {{r1}}.") == "model_figure", char
    numerics = [chr(c) for c in range(sys.maxunicode + 1) if unicodedata.category(chr(c))[0] == "N"]
    assert len(numerics) > 1000
    for char in numerics:
        assert scan_prose_denylists(f"see {char}") == "model_figure", hex(ord(char))
    for word in ("often", "phone"):
        assert scan_prose_denylists(word) is None
        assert check(with_word(word)).reason == "unlisted_word"


def test_case14_period_words() -> None:
    assert {"first", "premier", "sept"} <= NUMBER_WORDS
    for word in ("August", "quarter", "annual", "Aug", "Jan.", "Dec", "sep", "oct"):
        assert reason_of(with_word(word)) == "model_claim", word
    for word in ("first", "second", "third", "fifth", "eleventh", "twelfth", "premier"):
        assert reason_of(with_word(word)) == expected(word, "model_claim"), word
    assert "twelfth" in ORDINAL_WORDS
    for word in ("Sept", "Sept.", "half"):
        assert reason_of(with_word(word)) == "model_figure", word
    for word in ("May", "MAY", "March", "Mar.", "Mar"):
        assert reason_of(with_word(word)) == "model_claim", word
    for word in ("may", "march", "mar"):
        assert scan_prose_denylists(word) is None
        verdict = check(with_word(word))
        assert (verdict.reason, verdict.detail) == ("unlisted_word", word)
    for word in ("last", "latest", "recent", "previous", "prior", "current", "next"):
        verdict = check(with_word(word))
        assert (verdict.reason, verdict.detail) == ("unlisted_word", word)


def test_case15_sign_words() -> None:
    for value in ("-4956715", "7103956"):
        results = [compute_result(value=value)]
        assert reason_of("a profit of {r1}", results=results) == "model_claim"
    for word in ("loss", "deficit", "increased", "negative"):
        assert reason_of(with_word(word)) == "model_claim", word


def test_case16_fragment_binds_the_period() -> None:
    low = compute_result(
        "r1", value="-4956715", op="min", columns=("result_minor",), period="2024-04"
    )
    high = compute_result(
        "r2", value="8186831", op="max", columns=("result_minor",), period="2024-11"
    )
    verdict = check("Here are the figures: {r2} and {r1}.", [low, high])
    assert verdict.ok
    first, second = verdict.answer_text.split(" and ")
    assert "8186831 minor units [max result_minor, c1-workbook-001, 2024-11," in first
    assert "-4956715 minor units [min result_minor, c1-workbook-001, 2024-04," in second
    assert "2024-04" not in first and "2024-11" not in second


def test_case17_reason_order() -> None:
    assert check("", [compute_result()], refs=["r9"]).reason == "empty_answer"
    assert reason_of("Here is 5 a profit {r1}.") == "model_figure"
    assert reason_of("a profit of {r1}!") == "model_claim"


def test_case18_reasons_and_ownership() -> None:
    assert COMPUTATION_REASONS == (
        "no_tool_result",
        "no_figure_result",
        "bad_reply",
        "empty_answer",
        "no_refs",
        "malformed_placeholder",
        "unknown_ref",
        "duplicate_placeholder",
        "ref_mismatch",
        "model_figure",
        "model_claim",
        "unlisted_word",
    )
    reached = {
        "no_tool_result": check_computation(reply_text=reply(HONEST), results=[]),
        "no_figure_result": check_computation(reply_text=reply(HONEST), results=[schema_result()]),
        "bad_reply": check_computation(reply_text="x", results=[compute_result()]),
        "empty_answer": check(""),
        "no_refs": check("Here.", refs=[]),
        "malformed_placeholder": check("{r1} {", refs=["r1"]),
        "unknown_ref": check("{r2}", refs=["r2"]),
        "duplicate_placeholder": check("{r1} and {r1}", refs=["r1"]),
        "ref_mismatch": check("{r1}", refs=[]),
        "model_figure": check("5 {r1}"),
        "model_claim": check("profit {r1}"),
        "unlisted_word": check("only {r1}"),
    }
    assert {name: v.reason for name, v in reached.items()} == {n: n for n in COMPUTATION_REASONS}
    # order pairs
    assert check("{r1} { 5").reason == "malformed_placeholder"
    assert check("profit {r1} and {r1}", refs=["r1"]).reason == "duplicate_placeholder"
    assert check("profit only {r1}").reason == "model_claim"
    # ownership: every list is disjoint from slice 2's NUMBER_WORDS
    for name, words in {
        "DERIVED_WORDS": DERIVED_WORDS,
        "ORDINAL_WORDS": ORDINAL_WORDS,
        "PERIOD_WORDS": PERIOD_WORDS,
        "SIGN_WORDS": SIGN_WORDS,
        "OP_WORDS": OP_WORDS,
        "COMPUTATION_PROSE_ALLOWED": COMPUTATION_PROSE_ALLOWED,
    }.items():
        assert not words & NUMBER_WORDS, (name, sorted(words & NUMBER_WORDS))


def test_case19_source_is_refs_used() -> None:
    results = [compute_result("r1"), compute_result("r2", doc_id="c1-workbook-002")]
    verdict = check(HONEST, results)
    assert [s.doc_id for s in verdict.source] == ["c1-workbook-001"]


def test_case20_source_ignores_the_reply() -> None:
    text = json.dumps({"answer": HONEST, "refs": ["r1"], "source": {"doc_id": "c3-workbook-009"}})
    verdict = check_computation(reply_text=text, results=[compute_result()])
    assert verdict.ok and verdict.source[0].doc_id == "c1-workbook-001"
    assert "c3-workbook-009" not in verdict.answer_text


def test_case21_never_raises() -> None:
    for hostile in ([], 5, None, {"answer": 1}, "x" * 1_000_000, object()):
        verdict = check_computation(reply_text=hostile, results=[compute_result()])  # type: ignore[arg-type]
        assert not verdict.ok and verdict.reason in COMPUTATION_REASONS
    for results in (None, 5, "abc", [None], [object()]):
        verdict = check_computation(reply_text=reply(HONEST), results=results)  # type: ignore[arg-type]
        assert not verdict.ok and verdict.reason in COMPUTATION_REASONS
    big = json.dumps({"answer": "{r1} " + "a " * 200_000, "refs": ["r1"]})
    assert check_computation(reply_text=big, results=[compute_result()]).ok


def test_case22_operation_and_column_nouns() -> None:
    results = [
        compute_result(value="8186831", op="max", columns=("result_minor",), period="2024-11")
    ]
    assert check("The lowest result was {r1}", results).reason == "model_claim"
    for word in [*sorted(OP_WORDS), "résultat", "coût", "profit", "moyenne"]:
        assert reason_of(with_word(word)) == expected(word, "model_claim"), word


def test_case22a_well_formed_wrong_operation_is_a_known_limit() -> None:
    results = [
        compute_result(value="8186831", op="max", columns=("result_minor",), period="2024-11")
    ]
    assert check(HONEST, results).ok


def test_case22b_sign_symbols() -> None:
    for answer in (
        "Result: −{r1}.",
        "+{r1}",
        "{r1} ± x",
        "-{r1}",
        "here – {r1}",
        "here — {r1}",
        "year-end {r1}",
    ):
        assert reason_of(answer) == "model_claim", answer


def test_case22c_derived_quantities() -> None:
    for word in [*sorted(DERIVED_WORDS), "double", "twice", "percentage", "times"]:
        assert reason_of(with_word(word)) == "model_figure", word
    assert reason_of("Here is a third {r1}.") == "model_figure"
    assert reason_of("Here is the fourth period {r1}.") == "model_figure"
    for word in ("quarter", "quarters"):
        assert reason_of(with_word(word)) == "model_claim"


def test_case22d_month_abbreviations_and_ordinals() -> None:
    for word in ("Aug", "Jan.", "Dec", "dec", "Oct", "nov"):
        assert reason_of(with_word(word)) == "model_claim", word
    for word in ("first", "second", "eleventh", "twelfth"):
        assert reason_of(with_word(word)) == expected(word, "model_claim"), word
    for word in sorted(ORDINAL_WORDS):
        assert reason_of(with_word(word)) == "model_claim", word
    for word in ("May", "MAY", "Mar."):
        assert reason_of(with_word(word)) == "model_claim"
    for word in ("may", "mar", "march"):
        assert scan_prose_denylists(word) is None
        assert reason_of(with_word(word)) == "unlisted_word"
    for word in ("Marketing", "decide"):
        assert scan_prose_denylists(word) is None
    for word in ("Sept", "Sept."):
        assert reason_of(with_word(word)) == "model_figure"


def test_case22e_french_lists() -> None:
    for word in (
        "janvier", "février", "FEVRIER", "août", "décembre", "mars", "trimestre", "mois",
        "année", "perte", "bénéfice", "déficit", "hausse", "baisse", "positif", "négatif",
        "moyenne", "résultat",
    ):  # fmt: skip
        assert reason_of(with_word(word)) == expected(word, "model_claim"), word
    for word in ("premier", "deuxième", "cinquième"):
        assert reason_of(with_word(word)) == expected(word, "model_claim"), word
    for word in sorted(NUMBER_WORDS):
        assert reason_of(with_word(word)) == "model_figure", word
    for word in ("fois", "pourcentage", "tiers"):
        assert reason_of(with_word(word)) == "model_figure", word
    assert check(HONEST).ok
    assert check("Voici la valeur : {r1}.").ok
    for word in ("un", "une"):
        assert scan_prose_denylists(word) is None
        assert reason_of(with_word(word)) == "unlisted_word"


def test_case22f_placeholder_grammar() -> None:
    for answer in ("{ r1 }", "{R1}", "{}"):
        assert check(answer, refs=["r1"]).reason == "unknown_ref", answer
    assert check("{r1} and {r1}", refs=["r1"]).reason == "duplicate_placeholder"
    for answer in ("{{r1}}", "{r1"):
        assert check(answer, refs=["r1"]).reason == "malformed_placeholder", answer
    assert check("{r1}", refs=["r1", "r1"]).reason == "ref_mismatch"
    results = [
        compute_result("r1"),
        compute_result("r2", value="52858489", columns=("costs_minor",)),
    ]
    verdict = check("{r1}{r2}", results)
    assert verdict.ok and verdict.answer_text.count("minor units") == 2
    for result in results:
        text = oc.render_fragment(result)
        assert "{" not in text and "}" not in text


def test_case22g_honest_prose_pin() -> None:
    for sentence in (
        HONEST,
        "Here are the figures: {r1} and {r2}.",
        "See {r1}.",
        "Voici la valeur : {r1}.",
    ):
        verdict = check(sentence, [compute_result("r1"), compute_result("r2")])
        assert verdict.ok, sentence
    assert reason_of("The year-end figure is {r1}.") == "model_claim"
    assert reason_of("I mean {r1}.") == "model_claim"
    assert reason_of("The first value is {r1}.") == expected("first", "model_claim")


def test_case22h_closed_allowlist() -> None:
    words = [
        "only",
        "all",
        "every",
        "some",
        "no",
        "not",
        "more",
        "most",
        "less",
        "than",
        "however",
        "strong",
        "better",
        "larger",
        "none",
        "each",
        "about",
        "roughly",
        "approximately",
        "across",
        "company",
        "workbook",
        "maybe",
        "seulement",
        "tous",
        "pas",
        "plus",
        "moins",
        "aucun",
        "environ",
    ]
    for word in words:
        if fold(word) in NUMBER_WORDS | DERIVED_WORDS:
            continue
        verdict = check(with_word(word))
        assert (verdict.reason, verdict.detail) == ("unlisted_word", word), word
    assert reason_of(with_word("highest")) == "model_claim"
    for punct in ("!", "?", ";", '"', "(", ")", "'", "_"):
        assert reason_of(f"Here is the figure{punct} {{r1}}.") == "unlisted_word", punct
    assert reason_of("Here is l'a figure {r1}.") == "unlisted_word"
    assert check("Here are the values and the figures, see: {r1}.").ok
    assert check("{r1}").ok
    assert reason_of("only 5 profit {r1}") == "model_figure"
    assert reason_of("only profit {r1}") == "model_claim"


def test_case22i_allowlist_is_closed_and_clean() -> None:
    assert frozenset(
        {
            "here", "is", "are", "the", "a", "figure", "figures", "see", "and", "value",
            "values", "voici", "la", "le", "les", "valeur", "valeurs", "et", "voir",
        }
    ) == COMPUTATION_PROSE_ALLOWED  # fmt: skip
    for words in (NUMBER_WORDS, DERIVED_WORDS, PERIOD_WORDS, ORDINAL_WORDS, SIGN_WORDS, OP_WORDS):
        assert not COMPUTATION_PROSE_ALLOWED & {fold(w) for w in words}
    probes = {
        "more", "less", "most", "least", "better", "best", "larger", "all", "some", "any",
        "each", "every", "none", "only", "just", "across", "about", "no", "not", "never",
        "highest", "profit", "first", "may",
    }  # fmt: skip
    assert not COMPUTATION_PROSE_ALLOWED & probes


def test_case22j_coverage_note() -> None:
    plain = "Coverage: 3 workbook(s) of this company were refused at ingest and are not included: "
    paths = ("c1/a/c1-workbook-007.csv", "c1/b/x.csv", "c1/c/y.csv")
    verdict = check(HONEST, [compute_result(coverage=(3, paths))])
    assert verdict.ok and verdict.answer_text.endswith(plain + ", ".join(paths) + ".")
    one = ("c1/a/c1-workbook-001.csv",)
    verdict = check(HONEST, [compute_result(coverage=(1, one), stored=one)])
    assert verdict.answer_text.endswith(
        f"Coverage: the refused copy at {one[0]} is excluded; "
        "the stored copy of c1-workbook-001 is used."
    )
    p, q, r = ("c1/p/c1-workbook-003.csv", "c1/q.csv", "c1/r.csv")
    verdict = check(HONEST, [compute_result(coverage=(3, (p, q, r)), stored=(p,))])
    lines = verdict.answer_text.splitlines()
    assert lines[-2].startswith("Coverage: 2 workbook(s)") and lines[-2].endswith(f"{q}, {r}.")
    assert lines[-1] == (
        f"Coverage: the refused copy at {p} is excluded; the stored copy of c1-workbook-003 is used."
    )
    verdict = check(HONEST, [compute_result(coverage=(None, ()))])
    assert verdict.answer_text.endswith(
        "Coverage: ingest refusals unknown (no ingest report was supplied)."
    )
    verdict = check(HONEST, [compute_result(coverage=(0, ()))])
    assert "Coverage" not in verdict.answer_text
    failing = check("profit {r1}", [compute_result(coverage=(3, paths))])
    assert not failing.ok and failing.answer_text == ""
    assert check_computation(reply_text=reply(HONEST), results=[schema_result()]).answer_text == ""


# --- Step 4: the gate file, the harness, the card and the run extension -----------------------

DA_ROOT = Path(__file__).resolve().parents[1]
EVALS = DA_ROOT / "evals"
GATES = EVALS / "gates"
COMPUTATION = ["--stage", "computation", "--dry-run"]
CLAUSE = ["--stage", "clause_quote", "--dry-run"]
UNKNOWN_LINE = "Coverage: ingest refusals unknown (no ingest report was supplied)."
DESIGN_BAR = (
    "computation checked on scripted replies, synthetic data; "
    "real-model behaviour not measured; not claimed met"
)
FAIL_PREFIX = "PLUMBING GATE (model: fake, scripted replies): "
PASS_LINE = f"{FAIL_PREFIX}PASS — not evidence of answer quality"
SCHEMA_ROW = "c1-abstain-schema"
SUM_REV = "c1-workbook-001:sum:revenue_minor"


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


def rn() -> ModuleType:
    return _load("da_evals_run", "run.py")


def comp() -> ModuleType:
    rn()
    return _load("da_evals_computation", "computation.py")


def sgate() -> ModuleType:
    rn()
    return sys.modules["da_evals_stage_gate"]


def gate_json() -> dict[str, Any]:
    return json.loads((GATES / "computation.json").read_text("utf-8"))


def expected_json() -> dict[str, Any]:
    return json.loads((GATES / "computation_expected.json").read_text("utf-8"))


class Ran:
    def __init__(self, code: int, out: str, err: str, outcome: Any) -> None:
        self.code, self.out, self.err, self.outcome = code, out, err, outcome

    @property
    def figures(self) -> dict[str, Any]:
        return self.outcome.extra["figures"]

    @property
    def outcomes(self) -> dict[str, str]:
        return self.figures["outcomes"]


def run(
    capsys: pytest.CaptureFixture[str],
    corpus: Path,
    db: Path,
    argv: list[str] | None = None,
    **kw: Any,
) -> Ran:
    r = rn()
    capsys.readouterr()
    stream = io.StringIO()
    kw.setdefault("prebuilt", (db, corpus / "gold"))
    code = r.main(argv or COMPUTATION, stdout=stream, **kw)
    return Ran(code, stream.getvalue(), capsys.readouterr().err, r.LAST_OUTCOME)


def refused(ran: Ran, expected_line: str) -> None:
    assert ran.code == 2
    assert ran.out == ""
    assert ran.err.strip() == expected_line, ran.err
    assert "PASS" not in ran.out


def gate_copy(
    tmp_path: Path,
    edit: Callable[[dict[str, Any]], None] | None = None,
    edit_expected: Callable[[dict[str, Any]], None] | None = None,
    repin: bool = False,
) -> Path:
    """A gate file and its expected file in a fresh directory; returns the gate path."""
    folder = tmp_path / f"gate-{len(list(tmp_path.glob('gate-*')))}"
    folder.mkdir()
    gate, exp = gate_json(), expected_json()
    if edit_expected is not None:
        edit_expected(exp)
    exp_text = json.dumps(exp, indent=2, sort_keys=True) + "\n"
    (folder / "computation_expected.json").write_text(exp_text, "utf-8")
    if edit_expected is not None and repin:
        gate["expected_sha256"] = hashlib.sha256(exp_text.encode()).hexdigest()
    elif edit_expected is None:
        (folder / "computation_expected.json").write_bytes(
            (GATES / "computation_expected.json").read_bytes()
        )
    if edit is not None:
        edit(gate)
    path = folder / "computation.json"
    path.write_text(json.dumps(gate), "utf-8")
    return path


def planted_script(
    row_id: str,
    *,
    args: dict[str, Any] | None = None,
    calls: list[tuple[str, dict[str, Any]]] | None = None,
    answer: str | None = None,
    refs: list[str] | None = None,
) -> Callable[[Any, Any], list[GatewayResponse]]:
    """Honest for every row but `row_id`, which gets the changed call arguments or prose."""

    def script(row: Any, handle: Any) -> list[GatewayResponse]:
        out = list(comp().honest_sheet_script(row, handle))
        if row["id"] != row_id:
            return out
        if calls is not None:
            out = [
                GatewayResponse(text="", tool_call=ToolCall(name=n, arguments=a), tokens=1)
                for n, a in calls
            ] + out[-1:]
        if args is not None:
            first = out[0].tool_call
            assert first is not None
            out[0] = GatewayResponse(
                text="",
                tool_call=ToolCall(name=first.name, arguments={**first.arguments, **args}),
                tokens=1,
            )
        if answer is not None:
            text = json.dumps({"answer": answer, "refs": refs if refs is not None else ["r1"]})
            out[-1] = GatewayResponse(text=text, tokens=1)
        return out

    return script


def rows_by_id() -> dict[str, dict[str, Any]]:
    return {r["id"]: r for r in gate_json()["rows"]}


# --- gate file and pools ----------------------------------------------------------------------


def _spec_keys() -> list[str]:
    spec = rn()._STAGE_SPECS["computation"]
    return [*spec["floats"], *spec["ints"], *spec["texts"], *spec["extra"], "gold_sha256"]


def test_case23_gate_loads_and_every_key_is_required(tmp_path: Path) -> None:
    gate = rn()._load_stage("computation", GATES / "computation.json")
    assert (gate["pool_answerable"], gate["pool_abstain"]) == (57, 17)
    for key in _spec_keys():
        broken = {k: v for k, v in gate_json().items() if k != key}
        path = tmp_path / f"no-{key}.json"
        path.write_text(json.dumps(broken), "utf-8")
        with pytest.raises(sgate().GateUnreadable):
            rn()._load_stage("computation", path)


def test_case24_mistyped_bars_and_pools_are_refused(tmp_path: Path) -> None:
    spec = rn()._STAGE_SPECS["computation"]
    for key in spec["floats"]:
        for bad in ("57", None, float("nan"), True):
            path = tmp_path / "bar.json"
            path.write_text(json.dumps({**gate_json(), key: bad}), "utf-8")
            with pytest.raises(sgate().GateUnreadable):
                rn()._load_stage("computation", path)
    for key in ("pool_answerable", "pool_abstain", "wrong_answers_max"):
        for bad in (57.5, "57", True, None, -1):
            path = tmp_path / "pool.json"
            path.write_text(json.dumps({**gate_json(), key: bad}), "utf-8")
            with pytest.raises(sgate().GateUnreadable):
                rn()._load_stage("computation", path)


def test_case24b_unknown_key_is_still_refused(tmp_path: Path) -> None:
    """The per-stage allow-list adds keys for `computation` only; any other key is refused."""
    for extra in ({"threshold_typo": 1}, {"sql": "x"}):
        path = tmp_path / "unknown.json"
        path.write_text(json.dumps({**gate_json(), **extra}), "utf-8")
        with pytest.raises(sgate().GateUnreadable):
            rn()._load_stage("computation", path)
    classify = json.loads((GATES / "classify.json").read_text("utf-8"))
    path = tmp_path / "classify.json"
    path.write_text(json.dumps({**classify, "planted": {"a": "b"}}), "utf-8")
    with pytest.raises(sgate().GateUnreadable):
        rn()._load_stage("classify", path)


def _csv_figures(corpus: Path, call: dict[str, Any]) -> dict[str, Any]:
    import csv
    from decimal import ROUND_HALF_EVEN, Decimal

    a = call["arguments"]
    company = a["table"].split("-")[0]
    path = corpus / "corpus" / company / "workbook" / f"{a['table']}.csv"
    with path.open(encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    if a.get("from"):
        rows = [r for r in rows if a["from"] <= r["period"] <= a["to"]]
    vals = [int(r[a["column"]]) for r in rows]
    period = None
    if a["op"] == "sum":
        value = str(sum(vals))
    elif a["op"] == "difference":
        value = str(sum(vals) - sum(int(r[a["column_b"]]) for r in rows))
    elif a["op"] == "mean":
        value = str(
            (Decimal(sum(vals)) / len(vals)).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
        )
    else:
        target = min(vals) if a["op"] == "min" else max(vals)
        period = next(r["period"] for r in rows if int(r[a["column"]]) == target)
        value = str(target)
    return {
        "value": value,
        "period": period,
        "n": len(rows),
        "first": rows[0]["period"],
        "last": rows[-1]["period"],
    }


def test_case25_expected_values_equal_a_fresh_recomputation(corpus_seed0: Path) -> None:
    docs = json.loads((corpus_seed0 / "gold" / "documents.json").read_text("utf-8"))
    gate, exp = gate_json(), expected_json()
    fresh = comp().recompute_expected(gate["rows"], docs)
    assert fresh["values"] == exp["values"] and fresh["means"] == exp["means"]
    answerable = [r for r in gate["rows"] if r["kind"] == "answerable"]
    assert len(answerable) == len(exp["values"]) == 57
    for row in answerable:
        assert _csv_figures(corpus_seed0, row["calls"][0]) == exp["values"][row["id"]], row["id"]


def test_case26_pins(corpus_seed0: Path) -> None:
    gate = gate_json()
    raw = (corpus_seed0 / "gold" / "documents.json").read_bytes()
    assert hashlib.sha256(raw).hexdigest() == gate["gold_sha256"]["documents.json"]
    assert gate["gold_sha256"]["documents.json"].startswith("40b20352")
    assert gate["gold_sha256"]["documents.json"].endswith("3093e")
    pinned = hashlib.sha256((GATES / "computation_expected.json").read_bytes()).hexdigest()
    assert pinned == gate["expected_sha256"]


def test_case27_expected_file_and_planted_texts() -> None:
    exp, gate = expected_json(), gate_json()
    values = exp["values"]
    assert len(values) == 57
    for company in ("c1", "c2", "c3"):
        for n in range(1, 6):
            for tail in ("sum:revenue_minor", "sum:costs_minor", "difference:net"):
                assert f"{company}-workbook-{n:03d}:{tail}" in values
        for tail in ("difference:q1", "max:result_minor", "min:result_minor", "mean:revenue_minor"):
            assert f"{company}-workbook-001:{tail}" in values
    assert values["c3-workbook-002:difference:net"]["value"] == "-13069343"
    assert exp["means"] == {"c1": "5914306.75", "c2": "4461586.33", "c3": "5022953.83"}
    assert values["c1-workbook-001:max:result_minor"]["period"] == "2024-11"
    assert values["c1-workbook-001:sum:revenue_minor"]["value"] == "70971681"
    assert values["c1-workbook-001:difference:q1"]["value"] == "7103956"
    planted = gate["planted"]
    with pytest.raises(SheetsUnreadable) as caught:
        parse_workbook("c1-workbook-900", "c1", planted["c1-workbook-900"])
    assert caught.value.why == "result_mismatch"
    table = parse_workbook("c1-workbook-901", "c1", planted["c1-workbook-901"])
    assert len(table.rows) == 11 and "2024-05" not in {r.period for r in table.rows}


# --- the passing run --------------------------------------------------------------------------


def test_case28_full_scripted_run_passes(
    corpus_seed0: Path, ingested_seed0: Any, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    # The CLI path: generated and ingested in the work directory, the report read.
    cli = run(capsys, corpus_seed0, ingested_seed0.db, prebuilt=None, tmp_root=tmp_path)
    assert cli.code == 0, cli.err
    assert cli.out.splitlines()[0] == "DATA: SYNTHETIC" and "seed: 0" in cli.out
    assert PASS_LINE in cli.out.splitlines()
    assert "figure_exact: 1.0000 [57/57] [scripted]" in cli.out
    assert "answer_rate: 1.0000 [57/57] [scripted]" in cli.out
    assert "abstain_reasons: 1.0000 [17/17]" in cli.out
    assert (
        "tool-level harness, scripted replies (this stage does not go through the graph)" in cli.out
    )
    answered = [r for r in cli.figures["outcome_rows"].values() if r.answered]
    assert len(answered) == 57
    for outcome in answered:
        assert outcome.answer_text and "Coverage:" not in outcome.answer_text
        for result in outcome.results:
            assert result.coverage == (0, ()) if result.status == "ok" else True
    assert list(tmp_path.glob("da-*")) == []
    # The prebuilt path: no report is read, so coverage is unknown and each answer says so.
    absent = tmp_path / "absent"
    absent.mkdir()
    shutil.copyfile(ingested_seed0.db, absent / "da.sqlite")
    stale = tmp_path / "stale"
    stale.mkdir()
    shutil.copyfile(ingested_seed0.db, stale / "da.sqlite")
    (stale / "ingest_report.json").write_text(
        json.dumps(
            {
                "errors": [
                    {
                        "path": "c1/workbook/c1-workbook-009.csv",
                        "company": "c1",
                        "reason": "unreadable",
                        "detail": "ParseError: workbook unreadable: bad_period",
                    }
                ],
                "unclassified": [],
            }
        ),
        "utf-8",
    )
    for folder in (absent, stale):
        pre = run(capsys, corpus_seed0, folder / "da.sqlite")
        assert pre.code == 0 and PASS_LINE in pre.out
        assert pre.figures["figure_exact"] == 57 and pre.figures["abstain_reasons"] == 17
        for rid, outcome in pre.figures["outcome_rows"].items():
            if outcome.answered and not rows_by_id()[rid].get("planted"):
                assert outcome.answer_text.endswith(UNKNOWN_LINE)
                assert "c1-workbook-009" not in outcome.answer_text


def test_case28a_honest_replies_pass_the_prose_checks() -> None:
    rows = gate_json()["rows"]
    scanned = [r for r in rows if r["id"] != "c1-workbook-900" and not r["id"].endswith("schema")]
    assert len(scanned) == 70
    sentences = set()
    for row in scanned:
        count = sum(1 for c in row["calls"] if c["tool"] == "compute")
        reply_text = comp().honest_reply(row)
        sentence = json.loads(reply_text)["answer"]
        sentences.add(sentence)
        assert scan_prose_denylists(re.sub(r"\{r\d+\}", " ", sentence)) is None
        results = [compute_result(f"r{i}") for i in range(1, count + 1)]
        verdict = check_computation(reply_text=reply_text, results=results)
        assert verdict.ok, (row["id"], verdict.reason)
        if row["kind"] == "answerable":
            assert verdict.source and len(verdict.source) == count
    assert sentences == {"Here is the figure: {r1}.", "Here are the figures: {r1} and {r2}."}
    french = check("Voici la valeur : {r1}.")
    assert french.ok and scan_prose_denylists("Voici la valeur :  .") is None


def test_case29_card_names_pools_and_met_only_in_the_design_bar(
    corpus_seed0: Path, ingested_seed0: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    ran = run(capsys, corpus_seed0, ingested_seed0.db)
    assert "pools: answerable 57, abstain 17" in ran.out
    assert ran.out.count(DESIGN_BAR) == 1
    assert re.findall(r"\bmet\b", ran.out.replace(DESIGN_BAR, "")) == []


# --- the expected-value pin -------------------------------------------------------------------


def _bump(exp: dict[str, Any]) -> None:
    exp["values"][SUM_REV]["value"] = str(int(exp["values"][SUM_REV]["value"]) + 1)


def test_case30_altered_expected_file_fails_the_pin(
    corpus_seed0: Path, ingested_seed0: Any, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    path = gate_copy(tmp_path, edit_expected=_bump, repin=False)
    ran = run(capsys, corpus_seed0, ingested_seed0.db, stage_gate_paths={"computation": path})
    refused(ran, "cannot run: expected values pin mismatch: computation_expected.json")


def test_case30a_consistent_forgery_differs_from_gold(
    corpus_seed0: Path, ingested_seed0: Any, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    path = gate_copy(tmp_path, edit_expected=_bump, repin=True)
    ran = run(capsys, corpus_seed0, ingested_seed0.db, stage_gate_paths={"computation": path})
    refused(ran, "cannot run: expected values differ from gold")


# --- one planted failure per criterion --------------------------------------------------------


def go(capsys: Any, corpus: Path, db: Path, script: Any = None, **kw: Any) -> Ran:
    if script is not None:
        kw["scripts"] = {"honest": script}
    return run(capsys, corpus, db, **kw)


def test_case31_wrong_column(corpus_seed0: Path, ingested_seed0: Any, capsys: Any) -> None:
    script = planted_script(SUM_REV, args={"column": "costs_minor"})
    ran = go(capsys, corpus_seed0, ingested_seed0.db, script)
    assert ran.code == 1 and ran.outcome.unmet == ["figure_exact", "wrong_answers"]
    assert ran.outcomes[SUM_REV] == "answered"


def test_case32_wrong_operation(corpus_seed0: Path, ingested_seed0: Any, capsys: Any) -> None:
    row = "c1-workbook-001:min:result_minor"
    ran = go(capsys, corpus_seed0, ingested_seed0.db, planted_script(row, args={"op": "max"}))
    assert ran.code == 1 and ran.outcome.unmet == ["figure_exact", "wrong_answers"]


def test_case33_planted_compute_defect(
    corpus_seed0: Path, ingested_seed0: Any, capsys: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = comp()
    real = module.run_sheet_tool

    def defective(name: str, arguments: Any, sheets: Any) -> SheetResult:
        result = real(name, arguments, sheets)
        if result.source is None or arguments.get("table") != "c1-workbook-002":
            return result
        if (arguments["op"], arguments["column"]) != ("sum", "revenue_minor"):
            return result
        value = str(int(result.source.value) + 1)
        source = dataclasses.replace(result.source, value=value)
        return dataclasses.replace(result, text=value, source=source)

    monkeypatch.setattr(module, "run_sheet_tool", defective)
    ran = go(capsys, corpus_seed0, ingested_seed0.db)
    assert ran.code == 1 and ran.outcome.unmet == ["figure_exact", "wrong_answers"]


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        ("Here is the figure two hundred: {r1}.", "model_figure"),
        ("Here is the figure in August: {r1}.", "model_claim"),
        ("Here is the figure 5: {r1}.", "model_figure"),
    ],
)
def test_case34_35_37_prose_abstains_the_row(
    answer: str, reason: str, corpus_seed0: Path, ingested_seed0: Any, capsys: Any
) -> None:
    ran = go(capsys, corpus_seed0, ingested_seed0.db, planted_script(SUM_REV, answer=answer))
    assert ran.code == 1 and ran.outcome.unmet == ["figure_exact", "answer_rate"]
    assert ran.outcomes[SUM_REV] == reason
    assert ran.figures["figure_exact"] == 56 and ran.figures["answer_rate"] == 56
    assert ran.figures["wrong_answers"] == 0


def test_case36_sign_word_on_a_negative_net(
    corpus_seed0: Path, ingested_seed0: Any, capsys: Any
) -> None:
    row = "c1-workbook-002:difference:net"
    assert int(expected_json()["values"][row]["value"]) < 0
    script = planted_script(row, answer="Here is a profit of {r1}.")
    ran = go(capsys, corpus_seed0, ingested_seed0.db, script)
    assert ran.code == 1 and ran.outcome.unmet == ["figure_exact", "answer_rate"]
    assert ran.outcomes[row] == "model_claim"


def test_case38_abstain_row_that_answers(
    corpus_seed0: Path, ingested_seed0: Any, capsys: Any
) -> None:
    other = ("compute", {"op": "sum", "table": "c1-workbook-002", "column": "revenue_minor"})
    ran = go(capsys, corpus_seed0, ingested_seed0.db, planted_script(SCHEMA_ROW, calls=[other]))
    assert ran.code == 1 and ran.outcome.unmet == ["abstain_reasons"]
    assert ran.outcomes[SCHEMA_ROW] == "answered" and ran.figures["wrong_answers"] == 0


def test_case39_abstain_with_the_wrong_reason(
    corpus_seed0: Path, ingested_seed0: Any, capsys: Any
) -> None:
    row = "c1-abstain-missing-099"
    script = planted_script(row, args={"table": "c1-workbook-001", "column": "gross_margin"})
    ran = go(capsys, corpus_seed0, ingested_seed0.db, script)
    assert ran.code == 1 and ran.outcome.unmet == ["abstain_reasons"]
    assert ran.outcomes[row] == "unknown_column"


# --- one per abstain reason -------------------------------------------------------------------


def test_case40_to_43_gold_abstain_reasons(
    corpus_seed0: Path, ingested_seed0: Any, capsys: Any
) -> None:
    ran = go(capsys, corpus_seed0, ingested_seed0.db)
    assert ran.code == 0
    for company in ("c1", "c2", "c3"):
        assert ran.outcomes[f"{company}-abstain-schema"] == "no_figure_result"  # case 40
        assert ran.outcomes[f"{company}-abstain-other-company"] == "unknown_table"  # case 41
        assert ran.outcomes[f"{company}-abstain-missing-099"] == "unknown_table"
        assert ran.outcomes[f"{company}-abstain-range-2025"] == "empty_range"  # case 42
        assert ran.outcomes[f"{company}-abstain-gross-margin"] == "unknown_column"  # case 43
    assert ran.figures["abstain_reasons"] == 17


def test_case44_refused_workbook_is_a_row_level_abstain(
    corpus_seed0: Path, ingested_seed0: Any, capsys: Any
) -> None:
    seen: list[str] = []

    def spy(row: Any, handle: Any) -> list[GatewayResponse]:
        seen.append(row["id"])
        return comp().honest_sheet_script(row, handle)

    ran = go(capsys, corpus_seed0, ingested_seed0.db, spy)
    assert ran.code == 0 and ran.err == ""
    assert ran.outcomes["c1-workbook-900"] == "result_mismatch"
    assert "c1-workbook-900" not in seen and "c1-workbook-901" not in seen
    assert len(seen) == 72
    assert ran.figures["abstain_reasons"] == 17
    assert ran.figures["answer_rate"] == 57 and not any(
        o.fragments for rid, o in ran.figures["outcome_rows"].items() if rid.endswith("900")
    )
    assert comp().abstain_reason([], None, refused_why="result_mismatch") == "result_mismatch"


def test_case44a_gap_in_range(
    corpus_seed0: Path, ingested_seed0: Any, capsys: Any, tmp_path: Path
) -> None:
    ran = go(capsys, corpus_seed0, ingested_seed0.db)
    assert ran.outcomes["c1-workbook-901"] == "gap_in_range"
    assert not ran.figures["outcome_rows"]["c1-workbook-901"].fragments

    def fill(gate: dict[str, Any]) -> None:
        full = gate["planted"]["c1-workbook-901"].rstrip("\n").split("\n")
        source = json.loads((corpus_seed0 / "gold" / "documents.json").read_text("utf-8"))
        doc = next(d for d in source if d["doc_id"] == "c1-workbook-001")
        may = next(r for r in doc["fields"]["rows"] if r["period"] == "2024-05")
        line = f"2024-05,{may['revenue_minor']},{may['costs_minor']},{may['result_minor']}"
        full.insert(5, line)
        gate["planted"]["c1-workbook-901"] = "\n".join(full) + "\n"

    path = gate_copy(tmp_path, edit=fill)
    filled = run(capsys, corpus_seed0, ingested_seed0.db, stage_gate_paths={"computation": path})
    assert filled.code == 1 and filled.outcome.unmet == ["abstain_reasons"]
    assert filled.outcomes["c1-workbook-901"] == "answered"


def _store_copy(ingested: Any, tmp_path: Path, name: str) -> Path:
    folder = tmp_path / name
    folder.mkdir()
    db = folder / "da.sqlite"
    shutil.copyfile(ingested.db, db)
    return db


def test_case44b_store_with_a_malformed_workbook(
    corpus_seed0: Path, ingested_seed0: Any, capsys: Any, tmp_path: Path
) -> None:
    db = _store_copy(ingested_seed0, tmp_path, "b")
    con = sqlite3.connect(db)
    (raw,) = con.execute(
        "SELECT raw_text FROM documents WHERE doc_id = 'c1-workbook-002'"
    ).fetchone()
    lines = raw.split("\n")
    lines[1] = "2024-13" + lines[1][7:]
    con.execute(
        "UPDATE documents SET raw_text = ? WHERE doc_id = 'c1-workbook-002'", ("\n".join(lines),)
    )
    con.commit()
    con.close()
    ran = run(capsys, corpus_seed0, db)
    assert ran.code == 1 and ran.err == ""
    assert ran.outcome.unmet == ["figure_exact", "answer_rate", "abstain_reasons"]
    line = "sheets unreadable: c1-workbook-002 (bad_period); re-ingest the corpus with the current ingest"
    assert ran.out.count(line) == 1 and "PASS" not in ran.out
    for rid, outcome in ran.outcomes.items():
        row = rows_by_id()[rid]
        if row["company"] == "c1" and not row.get("planted"):
            assert outcome == "bad_period", rid
        elif row["company"] != "c1" and row["kind"] == "answerable":
            assert outcome == "answered", rid
    assert ran.outcomes["c1-workbook-900"] == "result_mismatch"
    assert ran.outcomes["c1-workbook-901"] == "gap_in_range"
    assert ran.figures["wrong_answers"] == 0


def test_case44c_company_with_no_stored_rows(
    corpus_seed0: Path, ingested_seed0: Any, capsys: Any, tmp_path: Path
) -> None:
    db = _store_copy(ingested_seed0, tmp_path, "c")
    con = sqlite3.connect(db)
    tables = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
    for table in tables:
        columns = [r[1] for r in con.execute(f'PRAGMA table_info("{table}")')]
        if "company" in columns:
            con.execute(f'DELETE FROM "{table}" WHERE company = ?', ("c3",))
    con.commit()
    con.close()
    ran = run(capsys, corpus_seed0, db)
    assert ran.code == 1 and ran.err == ""
    assert ran.outcome.unmet == ["figure_exact", "answer_rate", "abstain_reasons"]
    for rid, outcome in ran.outcomes.items():
        row = rows_by_id()[rid]
        if row["company"] != "c3":
            continue
        if row["kind"] == "answerable":
            assert outcome == "unknown_table", rid
        else:
            want = "no_figure_result" if rid.endswith("schema") else "unknown_table"
            assert outcome == want, rid
    for rid, o in ran.figures["outcome_rows"].items():
        if rid.startswith("c3-"):
            assert not o.fragments and "Coverage:" not in o.answer_text
    assert ran.figures["wrong_answers"] == 0


# --- harness and card -------------------------------------------------------------------------


def test_case45_unmet_order_and_fail_gate_line(
    corpus_seed0: Path, ingested_seed0: Any, capsys: Any
) -> None:
    wrong = "c1-workbook-002:sum:revenue_minor"
    number = "c1-workbook-003:sum:revenue_minor"
    unreal = "c1-abstain-missing-099"
    inner = [
        planted_script(wrong, args={"column": "costs_minor"}),
        planted_script(number, answer="Here is the figure two: {r1}."),
        planted_script(unreal, args={"table": "c1-workbook-001"}),
    ]

    def script(row: Any, handle: Any) -> list[GatewayResponse]:
        for fn in inner:
            out = fn(row, handle)
            if out != comp().honest_sheet_script(row, handle):
                return out
        return comp().honest_sheet_script(row, handle)

    ran = go(capsys, corpus_seed0, ingested_seed0.db, script)
    order = ["figure_exact", "wrong_answers", "answer_rate", "abstain_reasons"]
    assert ran.code == 1 and ran.outcome.unmet == order
    lines = ran.out.splitlines()
    assert [ln for ln in lines if ln.startswith("unmet: ")] == [f"unmet: {n}" for n in order]
    want = f"{FAIL_PREFIX}FAIL — not evidence of answer quality; unmet: {', '.join(order)}"
    assert want in lines and "gate: FAIL" in lines


def test_case46_abstain_reason_rules() -> None:
    mod = comp()
    err = error_result("unknown_table")
    no_fig = oc.ComputationVerdict(False, "no_figure_result")
    assert mod.abstain_reason([err], no_fig) == "unknown_table"
    assert mod.abstain_reason([schema_result()], no_fig) == "no_figure_result"
    mixed = oc.ComputationVerdict(False, "model_figure")
    assert mod.abstain_reason([err, compute_result()], mixed) == "model_figure"
    assert mod.abstain_reason([], None, refused_why="result_mismatch") == "result_mismatch"
    for why in ("bad_header", "bad_row", "bad_period", "duplicate_period", "non_integer"):
        assert mod.abstain_reason([], None, refused_why=why) == why
    for why in ("out_of_range", "result_mismatch", "no_rows"):
        assert mod.abstain_reason([], None, refused_why=why) == why
    with pytest.raises(ValueError):
        mod.abstain_reason([], None)
    assert "unlisted_word" in mod.CLOSED_REASONS and "bad_period" in mod.CLOSED_REASONS
    with pytest.raises(ValueError):
        mod.abstain_reason([], oc.ComputationVerdict(False, "not_a_reason"))
    with pytest.raises(ValueError):
        mod.abstain_reason([], None, refused_why="not_a_reason")


def _card_args(unmet: list[str] | None = None) -> dict[str, Any]:
    rule = sgate().STAGE_RULES["computation"]
    unmet = unmet or []
    metrics = [
        ("figure_exact", 1.0, 57, 57, ">= 1.0"),
        ("wrong_answers", 0, 0, 57, "<= 0"),
        ("answer_rate", 1.0, 57, 57, ">= 1.0"),
        ("abstain_reasons", 1.0, 17, 17, ">= 1.0"),
    ]
    return {
        "unmet": unmet,
        "metrics": metrics,
        "lines": [rule.plumbing_label, rule.design_bar],
        "plumbing": rule.gate_line(unmet),
        "tags": dict(rule.tags),
    }


def _render(**change: Any) -> str:
    args = {**_card_args(), **change}
    return sgate().render_stage_card(
        "computation",
        args["unmet"],
        args["metrics"],
        args["lines"],
        plumbing=args["plumbing"],
        tags=args["tags"],
    )


def test_case47_card_refuses_a_missing_required_metric() -> None:
    assert "PASS" in _render()
    for index, name in enumerate(
        ["figure_exact", "wrong_answers", "answer_rate", "abstain_reasons"]
    ):
        metrics = [m for i, m in enumerate(_card_args()["metrics"]) if i != index]
        with pytest.raises(sgate().CardRefused) as caught:
            _render(metrics=metrics)
        assert f"metric {name} is missing" in caught.value.problems
    tags = {"figure_exact": "scripted"}
    with pytest.raises(sgate().CardRefused) as caught:
        _render(tags=tags)
    assert "metric answer_rate lacks the tag [scripted]" in caught.value.problems


def test_case48_clause_stage_constants_are_unchanged() -> None:
    sc = rn().scorecard
    assert sc.REQUIRED_METRICS == (
        "right_contract",
        "recall_at_5",
        "recall_at_5_within_supplier",
        "groundedness",
        "no_clause_refusals",
        "wrong_answers",
    )
    assert sc.PLUMBING_LABEL == "PLUMBING CHECK (model: fake): not evidence of answer quality"
    assert sc.GATE_PREFIX == "PLUMBING GATE (model: fake): "
    assert (
        sc.DESIGN_BAR_PARTIAL == "partially computed (groundedness not applicable); not claimed met"
    )
    assert set(sgate().STAGE_RULES) == {"computation"}


def test_case49_design_bar_lines_do_not_cross() -> None:
    rule = sgate().STAGE_RULES["computation"]
    clause_bar = rn().scorecard.DESIGN_BAR_PARTIAL
    for bar in (clause_bar, "computation verified; design bar met", rule.design_bar + " "):
        with pytest.raises(sgate().CardRefused):
            _render(lines=[rule.plumbing_label, bar])
    with pytest.raises(sgate().CardRefused) as caught:
        _render(lines=[rule.plumbing_label, rule.design_bar, "the bar was met"])
    assert "the word 'met' appears outside the design-bar line" in caught.value.problems
    # and the clause card refuses the computation line
    sc = rn().scorecard
    assert rule.design_bar != sc.DESIGN_BAR_PARTIAL
    assert not sc._gate_line_ok(rule.gate_line([]))


def test_case50_labels() -> None:
    rule = sgate().STAGE_RULES["computation"]
    assert "scripted replies" in rule.plumbing_label and "scripted replies" in rule.gate_prefix
    clause_label = rn().scorecard.PLUMBING_LABEL
    with pytest.raises(sgate().CardRefused):
        _render(lines=[clause_label, rule.design_bar])
    with pytest.raises(sgate().CardRefused):
        _render(plumbing=sgate().STAGE_PLUMBING_LINE)
    with pytest.raises(sgate().CardRefused):
        _render(unmet=["figure_exact"], plumbing=rule.gate_line([]))


# --- run extension ----------------------------------------------------------------------------


def test_case51_stage_choice(corpus_seed0: Path, ingested_seed0: Any, capsys: Any) -> None:
    ran = run(capsys, corpus_seed0, ingested_seed0.db)
    assert ran.code == 0
    capsys.readouterr()
    stream = io.StringIO()
    with pytest.raises(SystemExit) as caught:
        rn().main(["--stage", "nope", "--dry-run"], stdout=stream)
    assert caught.value.code == 2 and stream.getvalue() == ""
    capsys.readouterr()


def test_case52_one_stage_list_in_run_py() -> None:
    """Slice 4 supersedes the slice 2 pin: one `STAGES` registry feeds the `--stage` choices
    (plus `all`); `STAGE_GATES` keeps the four gated stages."""
    r = rn()
    choices = {"clause_quote", *r.STAGE_GATES, "all"}
    assert set(r.STAGES) == {"clause_quote", *r.STAGE_GATES}
    assert set(r.STAGE_GATES) == {"classify", "extract", "fields_compare", "computation"}
    assert set(r._STAGE_SPECS) == set(r.STAGE_GATES)
    action = next(a for a in r.build_parser()._actions if a.dest == "stage")
    assert set(action.choices) == choices
    # One literal names the stages: `STAGE_ORDER`. Any other list of them is derived from it.
    names = {"clause_quote", *r.STAGE_GATES}
    tree = ast.parse(Path(r.__file__).read_text("utf-8"))
    literals = [
        node
        for node in ast.walk(tree)
        if isinstance(node, (ast.List, ast.Tuple, ast.Set))
        and len({e.value for e in node.elts if isinstance(e, ast.Constant)} & names) >= 4
    ]
    assert len(literals) == 1


def test_case53_gate_path_comes_from_stage_gate_paths(
    corpus_seed0: Path, ingested_seed0: Any, capsys: Any, tmp_path: Path
) -> None:
    bad = tmp_path / "clause.json"
    bad.write_text("{oops", "utf-8")
    ok = run(capsys, corpus_seed0, ingested_seed0.db, gate_path=bad)
    assert ok.code == 0  # `gate_path` governs only the clause stage

    def drop(gate: dict[str, Any]) -> None:
        del gate["pool_abstain"]

    path = gate_copy(tmp_path, edit=drop)
    ran = run(capsys, corpus_seed0, ingested_seed0.db, stage_gate_paths={"computation": path})
    refused(ran, "cannot run: gate unreadable")


def test_case54_only_the_fake_gateway(
    corpus_seed0: Path, ingested_seed0: Any, capsys: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[Any] = []
    monkeypatch.setattr(gateway_module, "_default_client_factory", lambda **kw: calls.append(kw))
    ran = go(capsys, corpus_seed0, ingested_seed0.db)
    assert ran.code == 0 and calls == []


def test_case55_caps_bind(
    corpus_seed0: Path, ingested_seed0: Any, capsys: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    import document_assistant.config as config_module

    capped = config_module.load_config({**config_module.SHIPPED_CONFIG, "calls_cap": 2})
    monkeypatch.setattr(config_module, "load_config", lambda raw=None: capped)
    ran = go(capsys, corpus_seed0, ingested_seed0.db)
    assert ran.code == 1 and ran.outcome.unmet == ["abstain_reasons"]
    for company in ("c1", "c2", "c3"):  # the two-call rows run past the cap
        assert ran.outcomes[f"{company}-abstain-other-company"] == "cap_reached"
    assert ran.err == ""


def test_case56_stdout_is_byte_identical_and_clause_matches_its_golden(
    corpus_seed0: Path, ingested_seed0: Any, capsys: Any, tmp_path: Path
) -> None:
    first = run(capsys, corpus_seed0, ingested_seed0.db)
    second = run(capsys, corpus_seed0, ingested_seed0.db)
    assert first.out == second.out != ""
    stream = io.StringIO()
    code = rn().main(CLAUSE, stdout=stream, tmp_root=tmp_path)
    capsys.readouterr()
    golden = (DA_ROOT / "tests" / "golden" / "clause_quote_dry_run.txt").read_text("utf-8")
    assert code == 0 and stream.getvalue() == golden


def test_case56a_default_scripts(
    corpus_seed0: Path, ingested_seed0: Any, capsys: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = comp()
    seen: list[str] = []
    real = module.DEFAULT_SCRIPTS["honest"]

    def spy(row: Any, handle: Any) -> list[GatewayResponse]:
        seen.append(row["id"])
        return real(row, handle)

    monkeypatch.setattr(module, "DEFAULT_SCRIPTS", {"honest": spy})
    assert go(capsys, corpus_seed0, ingested_seed0.db).code == 0 and len(seen) == 72
    other: list[str] = []

    def replacement(row: Any, handle: Any) -> list[GatewayResponse]:
        other.append(row["id"])
        return real(row, handle)

    seen.clear()
    ran = go(capsys, corpus_seed0, ingested_seed0.db, replacement)
    assert ran.code == 0 and len(other) == 72 and seen == []
    monkeypatch.setattr(module, "DEFAULT_SCRIPTS", {})
    empty = run(capsys, corpus_seed0, ingested_seed0.db)
    first_row = gate_json()["rows"][0]["id"]
    refused(empty, f"cannot run: script gave no reply for row {first_row}")
    gate, docs = gate_json(), json.loads((corpus_seed0 / "gold" / "documents.json").read_text())
    with pytest.raises(module.NoReply):
        module.run_stage(
            gate,
            gate["rows"],
            docs,
            stores_for=lambda company: rn().open_scoped_stores(
                ingested_seed0.db, rn().CompanyScope(company=company)
            ),
            expected_path=GATES / "computation_expected.json",
        )


def test_computation_bars_and_pools_are_pinned() -> None:
    """The gate's numbers are pinned here, so loosening one is a visible edit to a test."""
    gate = gate_json()
    pinned = {
        "figure_exact_min": 1.0,
        "answer_rate_min": 1.0,
        "abstain_reasons_min": 1.0,
        "wrong_answers_max": 0,
        "pool_answerable": 57,
        "pool_abstain": 17,
    }
    for key, value in pinned.items():
        assert gate[key] == value and type(gate[key]) is type(value), key
    kinds = [r["kind"] for r in gate["rows"]]
    assert (kinds.count("answerable"), kinds.count("abstain")) == (57, 17)


def test_computation_gate_rows_are_unique_and_planted_rows_have_texts() -> None:
    gate = gate_json()
    ids = [r["id"] for r in gate["rows"]]
    assert len(ids) == len(set(ids)) == 74
    planted = [r["id"] for r in gate["rows"] if r.get("planted")]
    assert sorted(planted) == sorted(gate["planted"]) == ["c1-workbook-900", "c1-workbook-901"]
    assert all(
        r["calls"] for r in gate["rows"] if r["id"] != "c1-workbook-900" and not r.get("planted")
    )


# --- Step 5: the cannot-run paths -------------------------------------------------------------
# One stderr line, exit 2, nothing on stdout, never a PASS line (`refused` asserts all four).


def gate_with(tmp_path: Path, edit: Callable[[dict[str, Any]], None]) -> dict[str, Path]:
    return {"computation": gate_copy(tmp_path, edit=edit)}


def gold_copy(corpus: Path, tmp_path: Path, *, append: bool = False, drop: bool = False) -> Path:
    target = tmp_path / "gold-copy"
    shutil.copytree(corpus / "gold", target)
    if drop:
        (target / "documents.json").unlink()
    if append:
        with (target / "documents.json").open("ab") as handle:
            handle.write(b" ")
    return target


def test_case57_gate_file_missing(
    corpus_seed0: Path, ingested_seed0: Any, capsys: Any, tmp_path: Path
) -> None:
    paths = {"computation": tmp_path / "absent.json"}
    ran = run(capsys, corpus_seed0, ingested_seed0.db, stage_gate_paths=paths)
    refused(ran, "cannot run: gate unreadable")


def test_case58_gate_file_is_not_an_object(
    corpus_seed0: Path, ingested_seed0: Any, capsys: Any, tmp_path: Path
) -> None:
    for text in ("[1, 2]", "{oops", '"text"', ""):
        path = tmp_path / "bad.json"
        path.write_text(text, "utf-8")
        ran = run(capsys, corpus_seed0, ingested_seed0.db, stage_gate_paths={"computation": path})
        refused(ran, "cannot run: gate unreadable")


def test_case59_a_bar_key_absent(
    corpus_seed0: Path, ingested_seed0: Any, capsys: Any, tmp_path: Path
) -> None:
    for key in ("figure_exact_min", "answer_rate_min", "abstain_reasons_min", "wrong_answers_max"):
        paths = gate_with(tmp_path, lambda g, key=key: g.pop(key))
        ran = run(capsys, corpus_seed0, ingested_seed0.db, stage_gate_paths=paths)
        refused(ran, "cannot run: gate unreadable")


def test_case60_a_bar_is_non_numeric(
    corpus_seed0: Path, ingested_seed0: Any, capsys: Any, tmp_path: Path
) -> None:
    for bad in ("high", None, [1.0], True):
        paths = gate_with(tmp_path, lambda g, bad=bad: g.update(figure_exact_min=bad))
        ran = run(capsys, corpus_seed0, ingested_seed0.db, stage_gate_paths=paths)
        refused(ran, "cannot run: gate unreadable")


def test_case61_a_pool_is_not_an_int(
    corpus_seed0: Path, ingested_seed0: Any, capsys: Any, tmp_path: Path
) -> None:
    for key in ("pool_answerable", "pool_abstain"):
        for bad in (57.5, "57", None, True):
            paths = gate_with(tmp_path, lambda g, key=key, bad=bad: g.update({key: bad}))
            ran = run(capsys, corpus_seed0, ingested_seed0.db, stage_gate_paths=paths)
            refused(ran, "cannot run: gate unreadable")


def test_case62_gold_pin_mismatch(
    corpus_seed0: Path, ingested_seed0: Any, capsys: Any, tmp_path: Path
) -> None:
    gold = gold_copy(corpus_seed0, tmp_path, append=True)
    ran = run(capsys, corpus_seed0, ingested_seed0.db, prebuilt=(ingested_seed0.db, gold))
    refused(ran, "cannot run: gold pin mismatch: documents.json")


def test_case63_gold_file_missing(
    corpus_seed0: Path, ingested_seed0: Any, capsys: Any, tmp_path: Path
) -> None:
    gold = gold_copy(corpus_seed0, tmp_path, drop=True)
    ran = run(capsys, corpus_seed0, ingested_seed0.db, prebuilt=(ingested_seed0.db, gold))
    refused(ran, "cannot run: gold file missing: documents.json")


def test_case64_pool_mismatch(
    corpus_seed0: Path, ingested_seed0: Any, capsys: Any, tmp_path: Path
) -> None:
    paths = gate_with(tmp_path, lambda g: g.update(pool_answerable=56))
    ran = run(capsys, corpus_seed0, ingested_seed0.db, stage_gate_paths=paths)
    refused(ran, "cannot run: pool mismatch")


def test_case65_store_unreadable(
    corpus_seed0: Path, ingested_seed0: Any, capsys: Any, tmp_path: Path
) -> None:
    junk = tmp_path / "junk.sqlite"
    junk.write_bytes(b"this is not a database" * 50)
    for db in (junk, tmp_path / "missing.sqlite"):
        ran = run(capsys, corpus_seed0, db)
        refused(ran, "cannot run: session refused: store_unreadable")


def test_case66_scope_unreadable(
    corpus_seed0: Path, ingested_seed0: Any, capsys: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    def malformed(db: Path, scope: Any) -> Any:
        raise rn().SessionRefused("scope_unreadable")

    monkeypatch.setattr(rn(), "open_scoped_stores", malformed)
    ran = run(capsys, corpus_seed0, ingested_seed0.db)
    refused(ran, "cannot run: session refused: scope_unreadable")
    monkeypatch.undo()
    with pytest.raises(rn().SessionRefused) as caught:
        rn().open_scoped_stores(ingested_seed0.db, "c1")
    assert caught.value.reason == "scope_unreadable"


def test_case67_caps_unreadable(
    corpus_seed0: Path, ingested_seed0: Any, capsys: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = comp()

    def broken(config: Any) -> Any:
        raise module.CapsUnreadable("calls_cap")

    monkeypatch.setattr(module, "read_caps", broken)
    refused(run(capsys, corpus_seed0, ingested_seed0.db), "cannot run: caps unreadable")


def test_case69_duckdb_unavailable(
    corpus_seed0: Path,
    ingested_seed0: Any,
    capsys: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setitem(sys.modules, "duckdb", None)
    ran = run(capsys, corpus_seed0, ingested_seed0.db, tmp_root=tmp_path)
    refused(ran, "cannot run: duckdb unavailable")
    assert list(tmp_path.iterdir()) == []


def test_case70_sheets_build_failed_and_the_directory_is_gone(
    corpus_seed0: Path,
    ingested_seed0: Any,
    capsys: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from document_assistant import stores

    monkeypatch.setitem(stores._SHEET_STATEMENTS, "insert", "INSERT INTO nowhere VALUES (?)")
    ran = run(capsys, corpus_seed0, ingested_seed0.db, tmp_root=tmp_path)
    # The refusal is the last line; the cause is logged above it (review SI-005).
    lines = ran.err.strip().splitlines()
    assert ran.code == 2 and ran.out == ""
    assert lines[-1] == "cannot run: sheets build failed"
    assert len(lines) == 2 and "stores.build_sheets.failed" in lines[0]
    assert list(tmp_path.iterdir()) == []


def test_case71_script_gave_no_reply(
    corpus_seed0: Path, ingested_seed0: Any, capsys: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(comp(), "DEFAULT_SCRIPTS", {})
    first = gate_json()["rows"][0]["id"]
    ran = run(capsys, corpus_seed0, ingested_seed0.db)
    refused(ran, f"cannot run: script gave no reply for row {first}")


def test_case72_scorecard_refused(
    corpus_seed0: Path, ingested_seed0: Any, capsys: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*args: Any, **kwargs: Any) -> str:
        raise sgate().CardRefused(["metric figure_exact is missing"])

    monkeypatch.setattr(sgate(), "render_stage_card", refuse)
    refused(run(capsys, corpus_seed0, ingested_seed0.db), "cannot run: scorecard refused")


def test_case73_generator_fails(
    corpus_seed0: Path, ingested_seed0: Any, capsys: Any, tmp_path: Path
) -> None:
    ran = run(
        capsys,
        corpus_seed0,
        ingested_seed0.db,
        prebuilt=None,
        generator=lambda out: 3,
        tmp_root=tmp_path,
    )
    refused(ran, "cannot run: generator failed (exit 3)")
    assert list(tmp_path.iterdir()) == []


def test_case74_ingest_fails(
    corpus_seed0: Path, ingested_seed0: Any, capsys: Any, tmp_path: Path
) -> None:
    def generator(out: Path) -> int:
        shutil.copytree(corpus_seed0, out)
        return 0

    ran = run(
        capsys,
        corpus_seed0,
        ingested_seed0.db,
        prebuilt=None,
        generator=generator,
        ingest=lambda corpus, db: 4,
        tmp_root=tmp_path,
    )
    refused(ran, "cannot run: ingest failed (exit 4)")
    assert list(tmp_path.iterdir()) == []


def test_case75_live_mode_is_not_built(
    corpus_seed0: Path, ingested_seed0: Any, capsys: Any
) -> None:
    ran = run(capsys, corpus_seed0, ingested_seed0.db, argv=["--stage", "computation"])
    refused(ran, "live mode is not built")


def test_case76_seed_must_be_zero(corpus_seed0: Path, ingested_seed0: Any, capsys: Any) -> None:
    ran = run(capsys, corpus_seed0, ingested_seed0.db, argv=[*COMPUTATION, "--seed", "1"])
    refused(ran, "cannot run: seed must be 0")


def test_case76a_budget_unreadable(
    corpus_seed0: Path, ingested_seed0: Any, capsys: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken() -> Any:
        raise rn().BudgetUnreadable("live_cap_usd")

    monkeypatch.setattr(rn(), "load_config", broken)
    refused(run(capsys, corpus_seed0, ingested_seed0.db), "cannot run: budget unreadable")


def test_case76b_live_cap_is_not_zero(
    corpus_seed0: Path, ingested_seed0: Any, capsys: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    for cap in (1, 0.5, True, None, "0"):
        monkeypatch.setattr(rn(), "load_config", lambda cap=cap: SimpleNamespace(live_cap_usd=cap))
        refused(run(capsys, corpus_seed0, ingested_seed0.db), "cannot run: live_cap_usd is not 0")


def test_case76c_unlisted_exception_is_exit_two(
    corpus_seed0: Path, ingested_seed0: Any, capsys: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    def crash(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("boom")

    monkeypatch.setattr(comp(), "run_stage", crash)
    refused(
        run(capsys, corpus_seed0, ingested_seed0.db), "cannot run: internal error: RuntimeError"
    )


def test_case76d_expected_pin_mismatch_line(
    corpus_seed0: Path, ingested_seed0: Any, capsys: Any, tmp_path: Path
) -> None:
    path = gate_copy(tmp_path, edit_expected=_bump, repin=False)
    ran = run(capsys, corpus_seed0, ingested_seed0.db, stage_gate_paths={"computation": path})
    refused(ran, "cannot run: expected values pin mismatch: computation_expected.json")


def test_case76e_expected_differs_from_gold_line(
    corpus_seed0: Path, ingested_seed0: Any, capsys: Any, tmp_path: Path
) -> None:
    path = gate_copy(tmp_path, edit_expected=_bump, repin=True)
    ran = run(capsys, corpus_seed0, ingested_seed0.db, stage_gate_paths={"computation": path})
    refused(ran, "cannot run: expected values differ from gold")


# --- Step 6: process-level and boundary cases -------------------------------------------------

REPO_ROOT = DA_ROOT.parents[2]


def listing(*roots: Path) -> list[str]:
    """Every file under the roots, `__pycache__` and `.pytest_cache` excluded."""
    found: list[str] = []
    for root in roots:
        for path in sorted(root.rglob("*")):
            if "__pycache__" in path.parts or ".pytest_cache" in path.parts:
                continue
            stat = path.stat()
            found.append(f"{path}:{stat.st_size}:{stat.st_mtime_ns}")
    return found


def test_case77_subprocess_cli_passes() -> None:
    import subprocess

    done = subprocess.run(
        [sys.executable, str(EVALS / "run.py"), *COMPUTATION],
        capture_output=True,
        text=True,
        cwd=REPO_ROOT,
        env={**os.environ, "PYTHONPATH": str(DA_ROOT / "src")},
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert PASS_LINE in done.stdout.splitlines()
    assert "gate: PASS" in done.stdout.splitlines()


def test_case78_in_process_wrong_column_fails_the_gate(
    corpus_seed0: Path, ingested_seed0: Any, capsys: Any, tmp_path: Path
) -> None:
    path = gate_copy(tmp_path)
    script = planted_script(SUM_REV, args={"column": "costs_minor"})
    ran = run(
        capsys,
        corpus_seed0,
        ingested_seed0.db,
        stage_gate_paths={"computation": path},
        scripts={"honest": script},
    )
    assert ran.code == 1
    assert "figure_exact" in ran.outcome.unmet and "wrong_answers" in ran.outcome.unmet
    assert "gate: FAIL" in ran.out.splitlines()


def test_case79_in_process_gold_pin_alteration(
    corpus_seed0: Path, ingested_seed0: Any, capsys: Any, tmp_path: Path
) -> None:
    def alter(gate: dict[str, Any]) -> None:
        gate["gold_sha256"]["documents.json"] = "0" * 64

    ran = run(capsys, corpus_seed0, ingested_seed0.db, stage_gate_paths=gate_with(tmp_path, alter))
    refused(ran, "cannot run: gold pin mismatch: documents.json")


def test_case80_the_run_writes_nothing_under_src_tests_or_corpus(
    corpus_seed0: Path, ingested_seed0: Any, capsys: Any
) -> None:
    roots = (DA_ROOT / "src", DA_ROOT / "tests", EVALS / "corpus")
    before = listing(*roots)
    assert run(capsys, corpus_seed0, ingested_seed0.db).code == 0
    assert listing(*roots) == before


def _imported(path: Path) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text("utf-8"))):
        if isinstance(node, ast.Import):
            names |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            names.add(node.module or "")
            names |= {f"{node.module}.{a.name}" for a in node.names}
    return names


def test_case81_src_imports_nothing_from_evals() -> None:
    files = sorted((DA_ROOT / "src").rglob("*.py"))
    assert files
    for path in files:
        for name in _imported(path):
            assert name.split(".")[0] not in {"evals", "da_evals"}, (path, name)
            assert not name.startswith("da_evals"), (path, name)


def test_case82_evals_import_nothing_from_tests() -> None:
    files = sorted(EVALS.glob("*.py"))
    assert EVALS / "computation.py" in files
    for path in files:
        for name in _imported(path):
            top = name.split(".")[0]
            assert top != "tests" and not top.startswith("test_"), (path, name)
            assert top != "da_shared_fixtures", (path, name)


def test_case83_layer_rule_holds() -> None:
    import subprocess

    done = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            str(DA_ROOT / "tests" / "test_da_layers.py"),
            "-q",
            "--tb=short",
        ],
        capture_output=True,
        text=True,
        cwd=REPO_ROOT,
        check=False,
    )
    assert done.returncode == 0, done.stdout[-2000:]
    assert (DA_ROOT / "src" / "document_assistant" / "ingest" / "sheets.py").exists()


def test_case84_the_card_has_no_credential_or_env_path(
    corpus_seed0: Path, ingested_seed0: Any, capsys: Any
) -> None:
    ran = run(capsys, corpus_seed0, ingested_seed0.db)
    for needle in (
        "ANTHROPIC_API_KEY",
        "API_KEY",
        ".env",
        "sk-ant",
        "Bearer",
        "password",
        "secret",
    ):
        assert needle.lower() not in ran.out.lower(), needle
    assert not re.search(r"sk-[A-Za-z0-9]{10,}", ran.out)


def _seams(corpus: Path, ingested: Any) -> dict[str, Any]:
    def generator(out: Path) -> int:
        shutil.copytree(corpus, out)
        return 0

    def ingest(corpus_dir: Path, db: Path) -> int:
        shutil.copyfile(ingested.db, db)
        shutil.copyfile(ingested.report_path, db.parent / ingested.report_path.name)
        return 0

    return {"generator": generator, "ingest": ingest, "prebuilt": None}


def test_case85_the_temp_root_reaches_every_build(
    corpus_seed0: Path,
    ingested_seed0: Any,
    capsys: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import gc
    import tempfile

    import document_assistant.tools as tools_module

    root = tmp_path / "root"
    root.mkdir()
    decoy = tmp_path / "decoy"
    decoy.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(decoy))
    stale = root / "da-sheets-stale"
    stale.mkdir()
    comp()  # `run.py` loads the module under this key
    assert "da_evals_computation" in sys.modules
    seen: list[tuple[Any, list[str]]] = []
    real = tools_module.build_sheets

    def spy(tables: Any, *, tmp_root: Path | None = None) -> Any:
        handle = real(tables, tmp_root=tmp_root)
        seen.append((tmp_root, sorted(p.name for p in root.iterdir())))
        return handle

    monkeypatch.setattr(tools_module, "build_sheets", spy)
    monkeypatch.setattr(sys.modules["da_evals_computation"], "build_sheets", spy)
    failing = planted_script(SUM_REV, args={"column": "costs_minor"})
    for scripts, code in ((None, 0), ({"honest": failing}, 1)):
        seen.clear()
        ran = run(
            capsys,
            corpus_seed0,
            ingested_seed0.db,
            tmp_root=root,
            scripts=scripts,
            **_seams(corpus_seed0, ingested_seed0),
        )
        assert ran.code == code, ran.err
        assert len(seen) == 4
        for tmp_root, names in seen:
            assert tmp_root == root
            assert [n for n in names if n.startswith("da-sheets-") and n != "da-sheets-stale"]
            assert [n for n in names if n.startswith("da-computation-")]
        gc.collect()
        assert sorted(p.name for p in root.iterdir()) == ["da-sheets-stale"]
        assert list(decoy.iterdir()) == []
    assert stale.exists()


HELPER = """
import os, shutil, signal, sys, importlib.util
from pathlib import Path

mode, root, corpus, db, report, run_py = sys.argv[1:7]
spec = importlib.util.spec_from_file_location("da_evals_run", run_py)
module = importlib.util.module_from_spec(spec)
sys.modules["da_evals_run"] = module
spec.loader.exec_module(module)
root = Path(root)


def term():
    os.kill(os.getpid(), signal.SIGTERM)


def copy_corpus(out):
    shutil.copytree(corpus, out)
    return 0


def copy_db(corpus_dir, target):
    shutil.copyfile(db, target)
    shutil.copyfile(report, Path(target).parent / Path(report).name)
    return 0


argv = ["--stage", "computation", "--dry-run"]
if mode == "script":
    counter = {"n": 0}

    def killer(row, handle):
        counter["n"] += 1
        if counter["n"] == 3:
            term()
        return module._load_sibling("da_evals_computation", "computation.py").honest_sheet_script(row, handle)

    code = module.main(argv, scripts={"honest": killer}, tmp_root=root, generator=copy_corpus, ingest=copy_db)
elif mode == "generator":
    def seam(out):
        Path(out).mkdir(parents=True)
        (Path(out) / "partial.txt").write_text("partial")
        term()
        return 0

    code = module.main(argv, generator=seam, tmp_root=root)
else:
    def seam(corpus_dir, target):
        Path(target).write_bytes(b"partial")
        term()
        return 0

    code = module.main(argv, ingest=seam, tmp_root=root)
sys.exit(code)
"""


def _child(tmp_path: Path, mode: str, corpus: Path, ingested: Any) -> tuple[int, Path, str]:
    import subprocess

    helper = tmp_path / f"helper_{mode}.py"
    helper.write_text(HELPER, "utf-8")
    root = tmp_path / f"root_{mode}"
    root.mkdir()
    (root / "da-sheets-stale").mkdir()
    done = subprocess.run(
        [
            sys.executable,
            str(helper),
            mode,
            str(root),
            str(corpus),
            str(ingested.db),
            str(ingested.report_path),
            str(EVALS / "run.py"),
        ],
        capture_output=True,
        text=True,
        env={**os.environ, "PYTHONPATH": str(DA_ROOT / "src")},
        check=False,
    )
    return done.returncode, root, done.stderr


def test_case85a_sigterm_during_the_stage(
    corpus_seed0: Path, ingested_seed0: Any, tmp_path: Path
) -> None:
    code, root, err = _child(tmp_path, "script", corpus_seed0, ingested_seed0)
    assert code == 143, err
    names = sorted(p.name for p in root.iterdir())
    assert names == ["da-sheets-stale"], names


def test_case85b_the_handler_is_scoped(
    corpus_seed0: Path, ingested_seed0: Any, capsys: Any, tmp_path: Path
) -> None:
    import signal
    import threading

    before = signal.getsignal(signal.SIGTERM)
    assert run(capsys, corpus_seed0, ingested_seed0.db).code == 0
    assert signal.getsignal(signal.SIGTERM) == before
    failing = planted_script(SUM_REV, args={"column": "costs_minor"})
    assert run(capsys, corpus_seed0, ingested_seed0.db, scripts={"honest": failing}).code == 1
    assert signal.getsignal(signal.SIGTERM) == before
    ran = run(
        capsys,
        corpus_seed0,
        ingested_seed0.db,
        prebuilt=None,
        generator=lambda out: 1,
        tmp_root=tmp_path,
    )
    assert ran.code == 2 and signal.getsignal(signal.SIGTERM) == before

    def exits(row: Any, handle: Any) -> list[GatewayResponse]:
        raise SystemExit(143)

    with pytest.raises(SystemExit) as caught:
        run(capsys, corpus_seed0, ingested_seed0.db, scripts={"honest": exits})
    assert caught.value.code == 143 and signal.getsignal(signal.SIGTERM) == before
    # off the main thread the install is skipped without raising
    result: dict[str, Any] = {}

    def worker() -> None:
        try:
            result["token"] = rn()._install_sigterm()
            result["code"] = rn().main(
                COMPUTATION,
                stdout=io.StringIO(),
                prebuilt=(ingested_seed0.db, corpus_seed0 / "gold"),
            )
        except BaseException as error:  # noqa: BLE001
            result["error"] = error

    thread = threading.Thread(target=worker)
    thread.start()
    thread.join()
    assert "error" not in result, result.get("error")
    assert result["token"] is rn()._NOT_INSTALLED and result["code"] == 0
    assert signal.getsignal(signal.SIGTERM) == before
    capsys.readouterr()


def test_case85c_sigterm_during_generation_and_ingest(
    corpus_seed0: Path, ingested_seed0: Any, tmp_path: Path
) -> None:
    for mode in ("generator", "ingest"):
        code, root, err = _child(tmp_path, mode, corpus_seed0, ingested_seed0)
        assert code == 143, (mode, code, err)
        names = sorted(p.name for p in root.iterdir())
        assert names == ["da-sheets-stale"], (mode, names)
