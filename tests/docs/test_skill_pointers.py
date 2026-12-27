"""Read-first pointers in a SKILL.md resolve inside that skill's own directory, and no skill
carries both spellings of the reference folder (`reference/` and `references/`)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SKILLS = sorted((ROOT / ".claude" / "skills").glob("*/SKILL.md"))
# `read <folder>/<file>.md first`, or a backticked/plain references/reference path ending in .md
POINTER = re.compile(r"(?:read\s+`?|`)((?:references?)/[\w./-]+\.md)`?", re.I)


def pointers(text: str) -> list[str]:
    return sorted(set(POINTER.findall(text)))


def test_walk_finds_skills() -> None:
    assert len(SKILLS) >= 20


@pytest.mark.parametrize("skill", SKILLS, ids=lambda p: p.parent.name)
def test_pointers_resolve_within_the_skill(skill: Path) -> None:
    for target in pointers(skill.read_text()):
        assert (skill.parent / target).is_file(), (
            f"{skill.parent.name}: points at {target}, missing"
        )


@pytest.mark.parametrize("skill", SKILLS, ids=lambda p: p.parent.name)
def test_one_reference_folder_spelling(skill: Path) -> None:
    both = (skill.parent / "reference").is_dir() and (skill.parent / "references").is_dir()
    assert not both, f"{skill.parent.name} has both reference/ and references/"


def test_teeth_a_dangling_pointer_is_found() -> None:
    text = "When running audit: read references/audit.md first."
    assert pointers(text) == ["references/audit.md"]
