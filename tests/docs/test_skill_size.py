"""SKILL.md size cap: after compaction only the first ~5,000 tokens of a skill are
re-attached, and under 500 lines is the documented recommendation.

Bytes (20,000, about 4 bytes a token) are a proxy for the token budget. The allowlist is the
burn-down of skills not yet split (plan 2026-12-26-scaffold-template-audit.md, Step 6). The
plan's seven are split; the three left are not in the plan and wait on a human decision.
Delete the allowlist when it is empty.
"""

from __future__ import annotations

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
MAX_BYTES = 20_000
MAX_LINES = 500
ALLOWLIST: set[str] = {
    # Not in the plan's list of seven (found 2026-12-27 by this test): over a limit today,
    # HELD for a human decision whether Step 6 extends to them.
    "design-system",  # template-only real file, not a symlink
    "langgraph-persistence",  # 568 lines, under the byte cap
    "langgraph-human-in-the-loop",  # 532 lines, under the byte cap
    # Split reverted 2026-12-27: src/prototyper/router.py and checks.py load this file's
    # stage sections by heading at runtime, so moving them to references/ hands the
    # prototyper a one-line pointer. Split it together with a router that follows pointers.
    "proto-design",
}


def skill_files() -> list[Path]:
    """Every SKILL.md under the root and template skills dirs, symlinks resolved so a file counts once."""
    seen: dict[Path, Path] = {}
    for d in (ROOT / ".claude" / "skills", ROOT / "template" / ".claude" / "skills"):
        for p in sorted(d.glob("*/SKILL.md")):
            seen.setdefault(p.resolve(), p)
    return sorted(seen)


def oversize(path: Path) -> str | None:
    data = path.read_bytes()
    n_lines = len(data.splitlines())
    if len(data) >= MAX_BYTES or n_lines >= MAX_LINES:
        return f"{path.parent.name}: {len(data)} bytes, {n_lines} lines (limits {MAX_BYTES} bytes, {MAX_LINES} lines)"
    return None


def test_walk_finds_skills() -> None:
    assert len(skill_files()) >= 20, "wrong glob: too few SKILL.md found"


def test_no_skill_over_the_cap_except_allowlisted() -> None:
    bad = [msg for p in skill_files() if (msg := oversize(p)) and p.parent.name not in ALLOWLIST]
    assert not bad, (
        "oversize skills (split them, or move text into the skill's references folder):\n"
        + "\n".join(bad)
    )


@pytest.mark.parametrize("name", sorted(ALLOWLIST))
def test_allowlist_entries_are_still_oversize(name: str) -> None:
    """A split skill must leave the allowlist, so the list only shrinks."""
    matches = [p for p in skill_files() if p.parent.name == name]
    assert matches, f"allowlisted skill {name} no longer exists: remove it"
    assert oversize(matches[0]), f"{name} is under the cap now: remove it from ALLOWLIST"
