"""Planted-defect tests: a fake judge must catch a misattributed claim, and not a true one."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from eval_cases import Case
from eval_judgments import GRADER_ERROR, parse_verdict, score_case
from eval_prompts import build_prompts, claim_prompt_id

CASE = Case("planted", "rag", "Which approach?", "One call.", "small")
TRUE_OUT = "### Findings\n- Recall was 0.81 on the support corpus (docs/source.md:1).\n"
PLANTED_OUT = "### Findings\n- Recall was 0.99 on the support corpus (docs/source.md:1).\n"


@pytest.fixture
def roots(tmp_path: Path) -> tuple[Path, Path]:
    repo = tmp_path / "repo"
    (repo / "docs").mkdir(parents=True)
    (repo / "docs" / "source.md").write_text("Recall was 0.81 on the support corpus.\n")
    course = tmp_path / "learn-ai-engineering"
    course.mkdir()
    return repo, course


def fake_judge(text: str) -> str:
    """Reads only the prompt: FAIL when the claim's figure is absent from the sources."""
    task = text.partition("## Task")[2]
    claim = task.partition("<claim>")[2].partition("</claim>")[0]
    sources = task.partition("<sources>")[2]
    figure = "0.99" if "0.99" in claim else "0.81"
    verdict = "PASS" if figure in sources else "FAIL"
    return f"<critique>Checked {figure}.</critique>\n<verdict>{verdict}</verdict>"


def claim_prompts(output: str, roots: tuple[Path, Path]):
    repo, course = roots
    prompts = build_prompts([CASE], {CASE.case_id: output}, (repo, course), course)
    return [p for p in prompts if p.prompt_id.startswith("claim_support")]


def test_the_planted_misattribution_is_caught(roots: tuple[Path, Path]) -> None:
    prompts = claim_prompts(PLANTED_OUT, roots)
    assert len(prompts) == 1
    assert parse_verdict(fake_judge(prompts[0].text)) == "FAIL"


def test_the_negative_control_passes(roots: tuple[Path, Path]) -> None:
    prompts = claim_prompts(TRUE_OUT, roots)
    assert parse_verdict(fake_judge(prompts[0].text)) == "PASS"


def test_ablation_without_the_source_the_planted_defect_is_not_caught(
    roots: tuple[Path, Path],
) -> None:
    """Strip the inlined source and the same judge cannot tell the two apart: the source is what catches it."""
    stripped = []
    for out in (TRUE_OUT, PLANTED_OUT):
        text = claim_prompts(out, roots)[0].text
        head, _, _ = text.partition("<sources>")
        stripped.append(parse_verdict(fake_judge(head + "<sources>\n</sources>")))
    assert stripped[0] == stripped[1] == "FAIL"  # both fail: no signal, so no discrimination


def test_the_planted_fail_reaches_the_score(roots: tuple[Path, Path]) -> None:
    _, course = roots
    prompt = claim_prompts(PLANTED_OUT, roots)[0]
    score = score_case(CASE, PLANTED_OUT, {prompt.prompt_id: fake_judge(prompt.text)}, course)
    assert score.claim_verdicts["FAIL"] == 1 and score.claim_verdicts["PASS"] == 0


def test_a_reply_with_no_verdict_is_a_grader_error_not_a_pass(roots: tuple[Path, Path]) -> None:
    _, course = roots
    prompt = claim_prompts(TRUE_OUT, roots)[0]
    reply = "<critique>I looked at it and it seems fine.</critique>"
    assert parse_verdict(reply) == GRADER_ERROR
    score = score_case(CASE, TRUE_OUT, {prompt.prompt_id: reply}, course)
    assert score.claim_verdicts[GRADER_ERROR] == 1
    assert score.claim_verdicts["PASS"] == 0


def test_claim_ids_make_distinct_prompt_ids(roots: tuple[Path, Path]) -> None:
    a = claim_prompts(TRUE_OUT, roots)[0].prompt_id
    b = claim_prompts(PLANTED_OUT, roots)[0].prompt_id
    assert a != b and claim_prompt_id("x", "y") != a


def test_the_claim_prompt_carries_the_cited_sentence_inlined(roots: tuple[Path, Path]) -> None:
    """Plumbing: the prompt carries the cited text; it does not test a real judge."""
    text = claim_prompts(PLANTED_OUT, roots)[0].text
    assert "Recall was 0.81 on the support corpus." in text
    assert 'status="inlined"' in text
