"""Text pins for the review skills' dimension and context files.

Proves the wording is present, not that a model obeys it. Planted-fault diffs for the
oracle-independence bullets live in `fixtures/oracle/` for a manual reporter dry run.
"""

from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SKILLS = REPO_ROOT / ".claude" / "skills"
FIXTURES = Path(__file__).parent / "fixtures" / "oracle"


def _text(path: Path) -> str:
    return re.sub(r"\s+", " ", path.read_text(encoding="utf-8"))


def test_oracle_independence_group_exists():
    t = _text(SKILLS / "review-shared" / "dimensions" / "review-testing.md")
    assert "### Oracle independence" in t
    assert "Expected value computed by the code under test" in t
    assert "Snapshot or golden regenerated from current output" in t
    assert "Mock that echoes the implementation" in t
    assert "Known miss: a literal re-implementation" in t


def test_oracle_fixtures_exist_one_per_bullet_plus_known_miss():
    names = {p.name for p in FIXTURES.glob("*.diff")}
    assert names == {
        "computed_expected.diff",
        "regenerated_golden.diff",
        "echo_mock.diff",
        "known_miss_literal.diff",
    }
    assert "known miss" in (FIXTURES / "known_miss_literal.diff").read_text()


def test_stage_2_treats_done_marks_as_claims():
    t = _text(SKILLS / "proto-review" / "SKILL.md")
    assert "Match / Deviation / Missing / Missing (claimed done)" in t
    assert "`Step N ✓ DONE` mark" in t
    assert "is a claim, not evidence" in t
    assert "`reporter: intent`" in t


def test_missing_claimed_done_blocker_validates_and_requests_changes(monkeypatch, capsys):
    import io
    import json

    from review.cli import main

    finding = {
        "id": "IN-001",
        "reporter": "intent",
        "category": "correctness",
        "evidence_state": "verified",
        "location": {"files": [{"path": "plan.md"}]},
        "claim": {"title": "Missing (claimed done)", "observation": "Step 3 marked DONE"},
        "severity": {"merge_impact": "blocker"},
        "comment_type": "request_change",
        "quoted_span": "### Step 3 ✓ DONE",
        "protects": "plan step 3",
    }
    payload = {
        "findings": [finding],
        "dispatch": [{"reporter": "intent", "status": "completed", "finding_count": 1}],
    }
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(payload)))
    assert main(["verdict"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["merge_decision"] == "request_changes"
    assert out["would_downgrade"] == []


def test_repo_context_row_loads_review_md_and_file_has_three_headings():
    t = _text(SKILLS / "review-shared" / "references" / "context-brief.md")
    assert "| `repo_context` | `CLAUDE.md`, `REVIEW.md` if present, `SANYI.md` if present |" in t
    review_md = (REPO_ROOT / "REVIEW.md").read_text(encoding="utf-8")
    for heading in ("## Block on", "## Human approval required", "## Output format"):
        assert heading in review_md
