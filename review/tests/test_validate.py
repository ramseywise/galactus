"""One accept, one reject per mechanism, and the reject reasons are tagged.

Fixtures are anchored on `review/tests/fixtures/anchor_source.py:14`, which
really does read `import anthropic` — the `quoted_span` check is only meaningful
against real source on disk. The anchor is a frozen fixture rather than
marketing-comms' `gateway.py` (the original anchor), because runs are live code
and the line kept moving.

If the anchor file is ever edited, `test_anchor_line_is_the_expected_source`
below fails *first* and says so, so the drift reads as "the anchor moved", not
as "the validator broke".
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from review.validate import validate_finding

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURES = Path(__file__).parent / "fixtures"


ANCHOR_PATH = "review/tests/fixtures/anchor_source.py"
ANCHOR_LINE = 14
ANCHOR_TEXT = "import anthropic"


def load(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}.json").read_text())


def test_anchor_line_is_the_expected_source():
    """Fail loudly when the anchor drifts, before the validator tests do.

    Every positive fixture quotes `import anthropic` at the anchor. If that line
    moves, the quoted_span check correctly rejects them — and six tests fail
    pointing at the validator instead of at the anchor. This test names the real
    cause: repoint the fixtures, never loosen the check.
    """
    lines = (REPO_ROOT / ANCHOR_PATH).read_text().splitlines()
    assert len(lines) >= ANCHOR_LINE, f"{ANCHOR_PATH} is shorter than line {ANCHOR_LINE}"
    actual = lines[ANCHOR_LINE - 1].strip()
    assert actual == ANCHOR_TEXT, (
        f"fixture anchor drifted: {ANCHOR_PATH}:{ANCHOR_LINE} reads {actual!r}, "
        f"expected {ANCHOR_TEXT!r}. Repoint the fixtures' start_line/end_line to "
        f"wherever {ANCHOR_TEXT!r} now lives; do not weaken the quoted_span check."
    )


def test_valid_finding_accepted():
    ok, reason, message = validate_finding(load("finding_valid"), repo_root=str(REPO_ROOT))
    assert ok, message
    assert reason == ""


@pytest.mark.parametrize(
    ("fixture", "expected_reason"),
    [
        ("finding_bad_prefix", "prefix"),
        ("finding_bad_quoted_span", "quoted_span"),
        ("finding_bad_sanyi", "sanyi"),
        ("finding_bad_citation", "citation"),
    ],
)
def test_malformed_finding_rejected_with_reason(fixture: str, expected_reason: str):
    ok, reason, message = validate_finding(load(fixture), repo_root=str(REPO_ROOT))
    assert not ok
    assert reason == expected_reason, message


def test_f7_load_verification_rejects_wrong_dimension():
    """A dispatch told to load `review_safety` that returns a CR- finding did
    not load the skill it was assigned. Under one shared agent this is the only
    in-band evidence of skill load."""
    ok, reason, _ = validate_finding(
        load("finding_valid"), assigned_reporter="safety", repo_root=str(REPO_ROOT)
    )
    assert not ok
    assert reason == "prefix"


def test_f7_passes_when_dimension_matches():
    ok, _, message = validate_finding(
        load("finding_valid"), assigned_reporter="correctness", repo_root=str(REPO_ROOT)
    )
    assert ok, message


def test_quoted_span_tolerates_whitespace_differences():
    data = load("finding_valid")
    data["quoted_span"] = "   import      anthropic  "
    ok, _, message = validate_finding(data, repo_root=str(REPO_ROOT))
    assert ok, message


def test_empty_quoted_span_rejected():
    data = load("finding_valid")
    data["quoted_span"] = "   "
    ok, reason, _ = validate_finding(data, repo_root=str(REPO_ROOT))
    assert not ok
    assert reason == "quoted_span"


def test_spec_bound_finding_with_citation_accepted():
    """F4 requires a citation only when a spec is invoked — supplying one clears it."""
    data = load("finding_bad_citation")
    data["spec_citation"] = ".claude/specs/agent-runtime.md#tool-side-effects"
    ok, _, message = validate_finding(data, repo_root=str(REPO_ROOT))
    assert ok, message


def test_spec_bound_finding_without_spec_mention_needs_no_citation():
    """The trigger is narrow on purpose: a runtime finding that rests on the
    code alone is not making a convention claim."""
    data = load("finding_bad_citation")
    data["claim"]["observation"] = "The adapter retries without a ceiling."
    data["basis"] = ["read the adapter"]
    ok, _, message = validate_finding(data, repo_root=str(REPO_ROOT))
    assert ok, message


def test_unknown_violation_code_rejected():
    data = load("finding_bad_sanyi")
    data["severity"]["violation_code"] = "ZZ-9"
    ok, reason, _ = validate_finding(data, repo_root=str(REPO_ROOT))
    assert not ok
    assert reason == "sanyi"


def test_unanchored_finding_is_kept_and_marked_not_verified():
    """No start line means check 4 has nothing to match. The finding passes,
    because a missing file has no line to cite, and `anchor_state` says the
    quote was never compared, so "accepted" is not read as "verified"."""
    from review.models import ReviewFinding
    from review.validate import anchor_state

    data = load("finding_valid")
    assert anchor_state(ReviewFinding.model_validate(data)) == "anchored"

    for loc in data["location"]["files"]:
        loc.pop("start_line", None)
        loc.pop("end_line", None)
    data["quoted_span"] = "text that appears nowhere in the file"

    ok, reason, _ = validate_finding(data, repo_root=str(REPO_ROOT))
    assert ok and reason == ""
    assert anchor_state(ReviewFinding.model_validate(data)) == "unanchored"


# --- apply_protects_rule -----------------------------------------------------


def _blocker(**over):
    from review.models import ReviewFinding

    base = {
        "id": "CR-001",
        "reporter": "correctness",
        "category": "correctness",
        "evidence_state": "verified",
        "location": {"files": [{"path": "a.py"}]},
        "claim": {"title": "t", "observation": "o"},
        "severity": {"merge_impact": "blocker"},
        "comment_type": "request_change",
        "quoted_span": "x = 1",
    }
    return ReviewFinding.model_validate({**base, **over})


def test_protects_rule_report_mode_changes_nothing():
    from review.validate import apply_protects_rule

    out, flagged = apply_protects_rule([_blocker()], mode="report")
    assert flagged == ["CR-001"]
    assert out[0].severity.merge_impact.value == "blocker"


def test_protects_rule_enforce_mode_downgrades_to_important_and_verdict_comments():
    from review.models import ReporterDispatchEntry
    from review.validate import apply_protects_rule
    from review.verdict import compute_verdict

    out, flagged = apply_protects_rule([_blocker(protects="   ")], mode="enforce")
    assert flagged == ["CR-001"]
    assert out[0].severity.merge_impact.value == "important"
    assert out[0].downgrade_note
    dispatch = [ReporterDispatchEntry(reporter="correctness", status="completed", finding_count=1)]
    assert compute_verdict(out, dispatch, [], 0).value == "comment"


def test_protects_rule_exempts_contracts_and_non_blockers():
    from review.validate import apply_protects_rule

    contracts = _blocker(
        id="CT-001",
        reporter="contracts",
        severity={"merge_impact": "blocker", "violation_code": "BY-2"},
    )
    important = _blocker(id="CR-002", severity={"merge_impact": "important"})
    out, flagged = apply_protects_rule([contracts, important], mode="enforce")
    assert flagged == []
    assert out[0].severity.merge_impact.value == "blocker"


def test_protects_rule_named_protects_is_not_flagged():
    from review.validate import apply_protects_rule

    _, flagged = apply_protects_rule([_blocker(protects="R-12 refund balance")], mode="enforce")
    assert flagged == []
