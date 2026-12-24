"""Tests for judge-result parsing and scoring: malformed replies, missing sources, determinism.

A malformed reply says something about the judge, not the output, so the contract is
GRADER_ERROR (never PASS, never FAIL). Tests marked `xfail(strict=True)` record inputs the
code accepts or crashes on where that contract says GRADER_ERROR; they flip to a failure
the day the behaviour is fixed, so the marker gets removed with the fix.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from collections import Counter
from pathlib import Path

import pytest

RUN_PATH = Path(__file__).resolve().parent.parent / "run.py"
_NAME = "prototyping_eval_run"
if _NAME in sys.modules and Path(sys.modules[_NAME].__file__).resolve() == RUN_PATH:
    run = sys.modules[_NAME]
else:
    spec = importlib.util.spec_from_file_location(_NAME, RUN_PATH)
    assert spec is not None and spec.loader is not None
    run = importlib.util.module_from_spec(spec)
    sys.modules[_NAME] = run
    spec.loader.exec_module(run)


def verdict_reply(verdict: str) -> str:
    return f"<critique>Reasoned.</critique>\n<verdict>{verdict}</verdict>"


def count_reply(count: str) -> str:
    return f"<critique>Listed.</critique>\n<count>{count}</count>"


CASE = run.Case(
    case_id="only-case",
    category="rag",
    prompt="We have 38 pages. What should we use?",
    minimum_solution="One LLM call with the file in the prompt.",
    minimum_size="very_small",
)

OUTPUT = """# task
Status: RESEARCHED

### Findings
- Recall was 0.81 on the support corpus (docs/source.md:1).
- Reranking helps a lot (docs/absent.md).

### Recommendation
Use one call.
"""


@pytest.fixture
def roots(tmp_path: Path) -> tuple[Path, Path]:
    repo = tmp_path / "repo"
    (repo / "docs").mkdir(parents=True)
    (repo / "docs" / "source.md").write_text("Recall was 0.81 on the support corpus.\n")
    course = tmp_path / "learn-ai-engineering"
    course.mkdir()
    return repo, course


# ---------------------------------------------------------------------------
# Well-formed replies parse
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("verdict", ["PASS", "FAIL", "CANNOT_GRADE"])
def test_well_formed_verdicts_parse(verdict: str) -> None:
    assert run.parse_verdict(verdict_reply(verdict)) == verdict


@pytest.mark.parametrize("count, expected", [("0", 0), ("3", 3), ("CANNOT_GRADE", "CANNOT_GRADE")])
def test_well_formed_counts_parse(count: str, expected: int | str) -> None:
    assert run.parse_count(count_reply(count)) == expected


# ---------------------------------------------------------------------------
# Malformed verdicts
# ---------------------------------------------------------------------------

MALFORMED_VERDICTS = {
    "not json or tags": "I think this passes.",
    "empty reply": "",
    "json instead of tags": json.dumps({"critique": "Reasoned.", "verdict": "PASS"}),
    "truncated before verdict": "<critique>Reasoned.</critique>\n<verdict>PA",
    "truncated mid critique": "<critique>Reasoned and then cut o",
    "verdict only, no critique": "<verdict>PASS</verdict>",
    "blank critique": "<critique>   </critique><verdict>PASS</verdict>",
    "wrong key (answer)": "<critique>Reasoned.</critique><answer>PASS</answer>",
    "wrong key (count for verdict)": "<critique>Reasoned.</critique><count>2</count>",
    "verdict outside the allowed set": verdict_reply("MAYBE"),
    "score instead of verdict": verdict_reply("0.9"),
    "lower case verdict": verdict_reply("pass"),
    "padded verdict": "<critique>Reasoned.</critique><verdict> PASS </verdict>",
    "two verdicts": verdict_reply("PASS") + "\n<verdict>FAIL</verdict>",
    "two critiques": "<critique>One.</critique>" + verdict_reply("PASS"),
    "text after the verdict": verdict_reply("PASS") + "\nHope that helps.",
    "verdict before critique": "<verdict>PASS</verdict><critique>Reasoned.</critique>",
}


@pytest.mark.parametrize("reply", MALFORMED_VERDICTS.values(), ids=MALFORMED_VERDICTS.keys())
def test_malformed_verdict_is_a_grader_error(reply: str) -> None:
    assert run.parse_verdict(reply) == run.GRADER_ERROR


# ---------------------------------------------------------------------------
# Malformed counts
# ---------------------------------------------------------------------------

MALFORMED_COUNTS = {
    "not json or tags": "There are two.",
    "truncated before count": "<critique>Listed.</critique>\n<count>2",
    "no critique": "<count>2</count>",
    "wrong key (verdict for count)": verdict_reply("PASS"),
    "negative count (out of range)": count_reply("-1"),
    "fractional count": count_reply("2.5"),
    "word, not a number": count_reply("two"),
    "empty count": count_reply(""),
    "lower case cannot_grade": count_reply("cannot_grade"),
    "two counts": count_reply("1") + "\n<count>2</count>",
    "text after the count": count_reply("1") + "\nDone.",
}


@pytest.mark.parametrize("reply", MALFORMED_COUNTS.values(), ids=MALFORMED_COUNTS.keys())
def test_malformed_count_is_a_grader_error(reply: str) -> None:
    assert run.parse_count(reply) == run.GRADER_ERROR


def test_non_ascii_digit_count_is_a_grader_error() -> None:
    assert run.parse_count(count_reply("\u0663")) == run.GRADER_ERROR


@pytest.mark.parametrize("wrong_type", [5, None, ["PASS"], {"verdict": "PASS"}])
def test_non_string_reply_is_a_grader_error(wrong_type: object) -> None:
    assert run.parse_verdict(wrong_type) == run.GRADER_ERROR  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Judgment files with the wrong shape
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "line",
    ['{"id": "a"}', '{"response": "x"}', '{"verdict": "PASS"}', "not json", "[1, 2]", "5"],
    ids=["no-response", "no-id", "wrong-keys", "not-json", "list-row", "scalar-row"],
)
def test_judgment_row_with_wrong_shape_is_rejected(tmp_path: Path, line: str) -> None:
    path = tmp_path / "judgments.jsonl"
    path.write_text(line + "\n")
    with pytest.raises(ValueError, match="expected id and response"):
        run.load_judgments(path)


def test_truncated_judgment_file_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "judgments.jsonl"
    path.write_text('{"id": "a", "response": "<critique>x</crit')
    with pytest.raises(ValueError, match="expected id and response"):
        run.load_judgments(path)


# ---------------------------------------------------------------------------
# Missing sources in a case
# ---------------------------------------------------------------------------


def test_claim_citing_a_missing_source_is_rendered_unresolved(roots: tuple[Path, Path]) -> None:
    repo, course = roots
    prompts = run.build_prompts([CASE], {CASE.case_id: OUTPUT}, (repo, course), course)
    claims = [p for p in prompts if p.metric == run.CLAIM_SUPPORT]
    assert len(claims) == 2
    by_text = {("docs/absent.md" in p.text): p.text for p in claims}
    assert 'status="unresolved"' in by_text[True]
    assert 'status="inlined"' in by_text[False]


def test_case_with_no_output_gets_no_prompts(roots: tuple[Path, Path]) -> None:
    repo, course = roots
    assert run.build_prompts([CASE], {}, (repo, course), course) == []


def test_claim_with_no_judgment_is_missing_not_failed(roots: tuple[Path, Path]) -> None:
    _, course = roots
    score = run.score_case(CASE, OUTPUT, {}, course)
    assert score.scope_fit == run.MISSING
    assert score.extra_components == run.MISSING
    assert score.claim_verdicts == Counter({run.MISSING: 2})


def test_output_with_no_citations_has_no_claim_verdicts(roots: tuple[Path, Path]) -> None:
    _, course = roots
    score = run.score_case(CASE, "### Recommendation\nUse one call.\n", {}, course)
    assert score.claims == 0
    assert score.claim_verdicts == Counter()


def test_malformed_replies_are_counted_as_grader_errors_not_scores(
    roots: tuple[Path, Path],
) -> None:
    _, course = roots
    replies = {
        run.scope_prompt_id(CASE.case_id): "PASS",
        run.components_prompt_id(CASE.case_id): count_reply("-1"),
        run.deferred_prompt_id(CASE.case_id): count_reply("1"),
    }
    score = run.score_case(CASE, OUTPUT, replies, course)
    assert score.scope_fit == run.GRADER_ERROR
    assert score.extra_components == run.GRADER_ERROR
    assert score.deferred_components == 1
    report = run.compute_report(
        [CASE],
        [score],
        missing_outputs=[],
        unexpected_outputs=[],
        unknown_judgments=[],
        judged=True,
        mode="judged",
    )
    assert report["complete"] is False
    assert report["evidence"]["scope_fit_primary"]["grader_errors"] == 1
    assert report["evidence"]["scope_fit_primary"]["pass"] == 0


# ---------------------------------------------------------------------------
# Determinism
# ---------------------------------------------------------------------------


def _all_replies(prompts: list) -> dict[str, str]:
    replies = {}
    for prompt in prompts:
        if prompt.metric in (run.EXTRA_COMPONENTS, run.DEFERRED_COMPONENTS):
            replies[prompt.prompt_id] = count_reply("1")
        else:
            replies[prompt.prompt_id] = verdict_reply("PASS")
    return replies


def test_scoring_the_same_inputs_twice_gives_identical_results(roots: tuple[Path, Path]) -> None:
    repo, course = roots
    prompts = run.build_prompts([CASE], {CASE.case_id: OUTPUT}, (repo, course), course)
    replies = _all_replies(prompts)

    first = run.score_case(CASE, OUTPUT, replies, course)
    second = run.score_case(CASE, OUTPUT, dict(replies), course)
    assert first == second

    def report(scores: list) -> dict:
        return run.score_outputs([CASE], {CASE.case_id: OUTPUT}, [], [], replies, course, "judged")

    assert json.dumps(report([first]), sort_keys=True) == json.dumps(
        report([second]), sort_keys=True
    )


def test_building_prompts_twice_gives_identical_prompts(roots: tuple[Path, Path]) -> None:
    repo, course = roots
    outputs = {CASE.case_id: OUTPUT}
    first = run.build_prompts([CASE], outputs, (repo, course), course)
    second = run.build_prompts([CASE], outputs, (repo, course), course)
    assert first == second
    assert [p.prompt_id for p in first] == [p.prompt_id for p in second]


def test_parsing_the_same_reply_twice_gives_identical_results() -> None:
    reply = verdict_reply("FAIL")
    assert run.parse_verdict(reply) == run.parse_verdict(reply) == "FAIL"
    assert run.parse_count(count_reply("2")) == run.parse_count(count_reply("2")) == 2
