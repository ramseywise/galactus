"""Pins six incident-derived clauses in the skills, so a reword cannot drop one silently.

Each row is (file, clause, incident, why). The clause is matched whitespace-normalised, so
a re-wrap does not trip it, and a failure message names the incident the clause came from.

This proves the text is PRESENT. It does not prove a model obeys it; that is what the
reviews and evals measure. Six rows, not "every rule": only clauses with a recorded
incident are pinned (step 1's oracle bullets are a design addition; "Open Questions first"
is a 2026-07-17 preference), and the proto-plan file carries two rows from one incident.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SKILLS = ".claude/skills"
DIMS = f"{SKILLS}/review-shared/dimensions"

CLAUSES = [
    (
        f"{SKILLS}/proto-plan/SKILL.md",
        "Re-measure before you count.",
        "2026-11-17: 112 vs 103 buttons (verification.md §11)",
        "an inherited count was carried into a plan without re-measuring",
    ),
    (
        f"{SKILLS}/proto-plan/SKILL.md",
        "### Measured",
        "2026-11-17: 112 vs 103 buttons (verification.md §11)",
        "the plan section where each re-measure command and result is recorded",
    ),
    (
        f"{DIMS}/review-testing.md",
        "Evidence base: `bug/marketing-comms-review-fixes`",
        "bug/marketing-comms-review-fixes: 300 green tests over a broken LLM port",
        "fakes that matched the broken seam certified it",
    ),
    (
        f"{DIMS}/review-safeguards.md",
        "Evidence base: `bug/marketing-comms-review-fixes`",
        "bug/marketing-comms-review-fixes: an eval that could not fail",
        "a scripted provider made the grounding rate incapable of dropping",
    ),
    (
        f"{DIMS}/review-silent-failure.md",
        "B-18, diskoe 2026-08-24",
        "B-18 diskoe 2026-08-24: 13 gated metrics nothing computed",
        "a gate whose only failure mode was that nobody wrote the check",
    ),
    (
        f"{SKILLS}/proto-review/SKILL.md",
        "`Missing (claimed done)`",
        "#92 item 9: a DONE mark taken as evidence",
        "Stage 2 must re-derive status from the diff, whatever the marks say",
    ),
]


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


@pytest.mark.parametrize(("file", "clause", "incident", "why"), CLAUSES, ids=lambda v: str(v)[:40])
def test_incident_clause_is_present(file, clause, incident, why):
    text = _norm((REPO_ROOT / file).read_text(encoding="utf-8"))
    assert _norm(clause) in text, (
        f"{file} lost the clause {clause!r}, which pins the incident [{incident}]: {why}"
    )


def test_table_has_six_rows():
    assert len(CLAUSES) == 6
