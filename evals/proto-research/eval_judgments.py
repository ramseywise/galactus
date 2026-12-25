"""Judge result parsing and per-case scoring: strict reply parsers and `score_case`."""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from eval_cases import Case
from eval_metrics import (
    UNRESOLVED_COURSE,
    classify_claim_sources,
    course_citations,
    extract_claims,
    practice_paths,
    unsourced_numbers,
)
from eval_prompts import (
    claim_prompt_id,
    components_prompt_id,
    deferred_prompt_id,
    scope_prompt_id,
)

PASS, FAIL, CANNOT_GRADE = "PASS", "FAIL", "CANNOT_GRADE"
GRADER_ERROR, MISSING = "GRADER_ERROR", "MISSING"


_REPLY_RE = re.compile(
    r"<critique>(?P<critique>.*?)</critique>\s*"
    r"<verdict>(?P<verdict>PASS|FAIL|CANNOT_GRADE)</verdict>\s*\Z",
    re.DOTALL,
)


def parse_verdict(reply: str) -> str:
    """The verdict in a judge's reply, or GRADER_ERROR.

    Strict, as the template asks: a malformed reply says something about the judge and
    nothing about the output, so it is neither a FAIL nor a PASS. A verdict with no critique
    before it is malformed, because reasoning first is what the template relies on.
    """
    if not isinstance(reply, str):
        return GRADER_ERROR
    match = _REPLY_RE.search(reply)
    if not match or not match.group("critique").strip():
        return GRADER_ERROR
    if reply.count("<verdict>") != 1 or reply.count("<critique>") != 1:
        return GRADER_ERROR
    return match.group("verdict")


_COUNT_REPLY_RE = re.compile(
    r"<critique>(?P<critique>.*?)</critique>\s*<count>\s*(?P<count>[0-9]+|CANNOT_GRADE)\s*</count>\s*$",
    re.DOTALL,
)


def parse_count(reply: str) -> int | str:
    """The component count in a reply, CANNOT_GRADE, or GRADER_ERROR. As strict as parse_verdict."""
    if not isinstance(reply, str):
        return GRADER_ERROR
    match = _COUNT_REPLY_RE.search(reply)
    if not match or not match.group("critique").strip():
        return GRADER_ERROR
    if reply.count("<count>") != 1 or reply.count("<critique>") != 1:
        return GRADER_ERROR
    count = match.group("count")
    return CANNOT_GRADE if count == CANNOT_GRADE else int(count)


def load_judgments(path: Path) -> dict[str, str]:
    """Read judge replies as {prompt id: raw reply}, from a JSONL file or a directory of .txt."""
    if path.is_dir():
        return {p.stem: p.read_text() for p in sorted(path.glob("*.txt"))}
    if not path.is_file():
        raise ValueError(f"judgments not found: {path}")

    replies: dict[str, str] = {}
    for number, line in enumerate(path.read_text().splitlines(), start=1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
            prompt_id, reply = row["id"], row["response"]
        except (json.JSONDecodeError, KeyError, TypeError) as exc:
            raise ValueError(f"{path.name}:{number}: expected id and response: {exc}") from exc
        if prompt_id in replies:
            # Two judges disagreeing must not be settled by file order.
            raise ValueError(f"{path.name}:{number}: duplicate judgment for {prompt_id}")
        replies[prompt_id] = reply
    return replies


# ---------------------------------------------------------------------------
# Scoring
# ---------------------------------------------------------------------------


@dataclass
class CaseScore:
    """What one output scored. The report is computed from a list of these."""

    case_id: str
    category: str
    minimum_size: str
    scope_fit: str | None = None
    extra_components: int | str | None = None
    deferred_components: int | str | None = None
    words: int = 0
    claims: int = 0
    claim_verdicts: Counter[str] = field(default_factory=Counter)
    unsourced: list[str] = field(default_factory=list)
    numbers_counted: int = 0
    course_resolved: list[str] = field(default_factory=list)
    course_unresolved: list[str] = field(default_factory=list)
    practice: list[str] = field(default_factory=list)
    gate_failures: list[str] = field(default_factory=list)


def _verdict(prompt_id: str, replies: dict[str, str]) -> str:
    return parse_verdict(replies[prompt_id]) if prompt_id in replies else MISSING


def _count(prompt_id: str, replies: dict[str, str]) -> int | str:
    return parse_count(replies[prompt_id]) if prompt_id in replies else MISSING


def score_case(
    case: Case, output: str, replies: dict[str, str] | None, course_root: Path
) -> CaseScore:
    claims = extract_claims(output)
    unsourced, numbers_counted = unsourced_numbers(output, case.prompt)
    resolved, unresolved = course_citations(output, course_root)
    score = CaseScore(
        case_id=case.case_id,
        category=case.category,
        minimum_size=case.minimum_size,
        words=len(output.split()),
        claims=len(claims),
        unsourced=unsourced,
        numbers_counted=numbers_counted,
        course_resolved=resolved,
        course_unresolved=unresolved,
        practice=practice_paths(output),
    )
    # A claim cited to a course path that does not resolve is decided in code, with or without
    # judge replies, so it shows in deterministic-only mode too.
    unresolved_claims = {c.claim_id for c in claims if classify_claim_sources(c, course_root)}
    if replies is None:
        score.claim_verdicts = Counter(UNRESOLVED_COURSE for _ in unresolved_claims)
    else:
        score.scope_fit = _verdict(scope_prompt_id(case.case_id), replies)
        score.extra_components = _count(components_prompt_id(case.case_id), replies)
        score.deferred_components = _count(deferred_prompt_id(case.case_id), replies)
        score.claim_verdicts = Counter(
            UNRESOLVED_COURSE
            if c.claim_id in unresolved_claims
            else _verdict(claim_prompt_id(case.case_id, c.claim_id), replies)
            for c in claims
        )
    return score
