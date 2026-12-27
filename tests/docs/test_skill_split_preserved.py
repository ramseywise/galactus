"""Moved skill text must exist after a split: a script diff over section bodies, not a grep of headings.

Per sub-step of plan 2026-12-26-scaffold-template-audit.md Step 6, save the original and run:

    git show HEAD:.claude/skills/<skill>/SKILL.md > $SCRATCH/<skill>.orig
    SKILL_SPLIT_ORIG=<skill>=$SCRATCH/<skill>.orig uv run pytest tests/docs/test_skill_split_preserved.py -q

Every section body of the original (split on `^#{1,4} ` headings, whitespace-normalised, the
heading line excluded) must appear in the concatenation of the new SKILL.md plus every file under
the skill's folder. A dropped section fails naming its heading, even if the heading text survives.
Without SKILL_SPLIT_ORIG the real-skill case skips; the teeth cases below always run.

Limit (accepted in the plan): a substring match does not catch a moved paragraph that was reworded.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
HEADING = re.compile(r"^#{1,4} .*$", re.M)


def _norm(text: str) -> str:
    return " ".join(text.split())


def sections(text: str) -> list[tuple[str, str]]:
    """(heading line, normalised body) for each heading; text before the first heading is ('', body)."""
    marks = list(HEADING.finditer(text))
    out: list[tuple[str, str]] = []
    if marks and text[: marks[0].start()].strip():
        out.append(("", _norm(text[: marks[0].start()])))
    for i, m in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
        out.append((m.group(0), _norm(text[m.end() : end])))
    return out


def missing_sections(original: str, skill_dir: Path) -> list[str]:
    corpus = _norm(
        " ".join(
            p.read_text()
            for p in sorted(skill_dir.rglob("*"))
            if p.is_file() and p.suffix in {".md", ".txt", ".yaml"}
        )
    )
    return [h or "<preamble>" for h, body in sections(original) if body and body not in corpus]


def test_teeth_dropped_paragraph_is_caught(tmp_path: Path) -> None:
    orig = (
        "# T\n\nintro text\n\n## Mode A\n\nalpha one. alpha two.\n\n## Mode B\n\nbeta body here.\n"
    )
    (tmp_path / "references").mkdir()
    (tmp_path / "SKILL.md").write_text(
        "# T\n\nintro text\n\n## Mode A\n\nRead references/a.md first.\n"
    )
    (tmp_path / "references" / "a.md").write_text("alpha one. alpha two.\n")
    assert missing_sections(orig, tmp_path) == ["## Mode B"]
    (tmp_path / "references" / "b.md").write_text("beta body here.\n")
    assert missing_sections(orig, tmp_path) == []
    (tmp_path / "references" / "b.md").write_text("beta body.\n")  # a paragraph cut down
    assert missing_sections(orig, tmp_path) == ["## Mode B"]


def test_heading_surviving_elsewhere_does_not_hide_a_dropped_body(tmp_path: Path) -> None:
    orig = "## Mode A\n\nthe real procedure\n"
    (tmp_path / "SKILL.md").write_text("## Mode A\n\nsee elsewhere\n")
    assert missing_sections(orig, tmp_path) == ["## Mode A"]


@pytest.mark.skipif(
    not os.environ.get("SKILL_SPLIT_ORIG"), reason="SKILL_SPLIT_ORIG=<skill>=<orig path> not set"
)
def test_split_skill_preserves_every_section() -> None:
    skill, _, orig = os.environ["SKILL_SPLIT_ORIG"].partition("=")
    skill_dir = ROOT / ".claude" / "skills" / skill
    assert skill_dir.is_dir(), skill_dir
    missing = missing_sections(Path(orig).read_text(), skill_dir)
    assert not missing, f"{skill}: section bodies not found after the split: {missing}"
