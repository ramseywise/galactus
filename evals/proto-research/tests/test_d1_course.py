"""UNRESOLVED_COURSE: a claim citing a course path that does not resolve is never a pass."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from eval_cases import Case
from eval_judgments import score_case
from eval_metrics import UNRESOLVED_COURSE, classify_claim_sources, extract_claims
from eval_prompts import build_prompts

CASE = Case("course", "rag", "Which approach?", "One call.", "small")


@pytest.fixture
def course_root(tmp_path: Path) -> Path:
    root = tmp_path / "learn-ai-engineering"
    (root / "generative-ai" / "notes").mkdir(parents=True)
    (root / "generative-ai" / "notes" / "01-rag.md").write_text("Recall was 0.81.\n")
    return root


def claim_of(text: str):
    claims = extract_claims(f"### Findings\n- {text}\n")
    assert len(claims) == 1
    return claims[0]


def test_a_resolving_course_path_is_classified_none(course_root: Path) -> None:
    claim = claim_of("Recall was 0.81 (course/generative-ai/notes/01-rag.md).")
    assert classify_claim_sources(claim, course_root) is None


def test_a_missing_course_path_is_unresolved(course_root: Path) -> None:
    claim = claim_of("Recall was 0.81 (course/generative-ai/notes/99.md).")
    assert classify_claim_sources(claim, course_root) == UNRESOLVED_COURSE


def test_an_escaping_course_path_is_unresolved(course_root: Path) -> None:
    (course_root.parent / "outside.md").write_text("secret")
    claim = claim_of("Recall was 0.81 (course/../outside.md).")
    assert classify_claim_sources(claim, course_root) == UNRESOLVED_COURSE


def test_one_bad_course_citation_among_good_ones_makes_the_claim_unresolved(
    course_root: Path,
) -> None:
    claim = claim_of(
        "Recall was 0.81 (course/generative-ai/notes/01-rag.md, course/generative-ai/notes/99.md)."
    )
    assert classify_claim_sources(claim, course_root) == UNRESOLVED_COURSE


def test_a_non_course_unresolved_path_is_not_unresolved_course(course_root: Path) -> None:
    claim = claim_of("Recall was 0.81 (docs/absent.md).")
    assert classify_claim_sources(claim, course_root) is None


def test_unresolved_course_gets_no_judge_prompt_and_is_never_a_pass(course_root: Path) -> None:
    output = "### Findings\n- Recall was 0.81 (course/generative-ai/notes/99.md).\n"
    prompts = build_prompts([CASE], {CASE.case_id: output}, (course_root,), course_root)
    assert not [p for p in prompts if p.prompt_id.startswith("claim_support")]
    # a reply planted under a claim id is not consulted: the verdict is UNRESOLVED_COURSE
    claim = extract_claims(output)[0]
    from eval_prompts import claim_prompt_id

    replies = {
        claim_prompt_id(
            CASE.case_id, claim.claim_id
        ): "<critique>ok</critique><verdict>PASS</verdict>"
    }
    score = score_case(CASE, output, replies, course_root)
    assert score.claim_verdicts[UNRESOLVED_COURSE] == 1
    assert score.claim_verdicts["PASS"] == 0
    # deterministic-only mode (no replies) records it too, and nothing else
    bare = score_case(CASE, output, None, course_root)
    assert dict(bare.claim_verdicts) == {UNRESOLVED_COURSE: 1}
    resolved = "### Findings\n- Recall was 0.81 (course/generative-ai/notes/01-rag.md).\n"
    assert dict(score_case(CASE, resolved, None, course_root).claim_verdicts) == {}


def test_a_resolving_course_claim_still_gets_a_prompt(course_root: Path) -> None:
    output = "### Findings\n- Recall was 0.81 (course/generative-ai/notes/01-rag.md).\n"
    prompts = build_prompts([CASE], {CASE.case_id: output}, (course_root,), course_root)
    assert [p for p in prompts if p.prompt_id.startswith("claim_support")]


def test_the_report_counts_unresolved_course_apart_from_cannot_grade(course_root: Path) -> None:
    from collections import Counter

    from eval_judgments import CANNOT_GRADE
    from eval_report import _verdict_summary

    summary = _verdict_summary(Counter({UNRESOLVED_COURSE: 2, CANNOT_GRADE: 1}))
    assert summary["unresolved_course"] == 2 and summary["cannot_grade"] == 1


def test_an_unresolved_non_course_citation_stays_cannot_grade_through_the_judge(
    course_root: Path,
) -> None:
    from eval_prompts import claim_prompt_id

    output = "### Findings\n- Recall was 0.81 (docs/missing.md).\n"
    claim = extract_claims(output)[0]
    reply = "<critique>No source.</critique><verdict>CANNOT_GRADE</verdict>"
    replies = {claim_prompt_id(CASE.case_id, claim.claim_id): reply}
    score = score_case(CASE, output, replies, course_root)
    assert score.claim_verdicts["CANNOT_GRADE"] == 1
    assert score.claim_verdicts[UNRESOLVED_COURSE] == 0
