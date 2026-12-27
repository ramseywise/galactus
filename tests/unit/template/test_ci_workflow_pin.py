"""Generated projects call galactus's reusable workflows at a full commit, never a ref that moves.

A branch ref (`@main`) moves with every push, so one bad push to galactus breaks the CI of
every generated project at once. A tag can be force-moved (and `v1` does not exist on
origin, so a tag pin does not even resolve). A 40-hex commit cannot move; Renovate's
github-actions manager bumps it. The pin carries a trailing comment saying what it is.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SCAFFOLD_WORKFLOWS = REPO_ROOT / "template" / "_scaffold" / ".github" / "workflows"

_USES_GALACTUS = re.compile(r"uses:\s*ramseywise/galactus/[^@\s]+@(\S+)(.*)")
_SHA = re.compile(r"[0-9a-f]{40}")
_COMMENT = re.compile(r"\s+#\s*\S")


def _refs() -> dict[str, tuple[str, str]]:
    return {
        path.name: (ref, rest)
        for path in SCAFFOLD_WORKFLOWS.glob("*.y*ml*")
        for ref, rest in _USES_GALACTUS.findall(path.read_text())
    }


def test_scaffold_workflows_pin_galactus_to_a_full_commit() -> None:
    refs = _refs()
    assert refs, f"no reusable galactus workflow call found in {SCAFFOLD_WORKFLOWS}"
    bad = {name: ref for name, (ref, _) in refs.items() if not _SHA.fullmatch(ref)}
    assert bad == {}, f"pin to a 40-hex commit, not a tag, branch or short SHA: {bad}"


def test_the_pin_carries_a_comment() -> None:
    bad = {name: rest for name, (_, rest) in _refs().items() if not _COMMENT.match(rest)}
    assert bad == {}, f"add a trailing '# <what this pin is>' comment: {bad}"


@pytest.mark.parametrize("ref", ["v1", "main", "6b2738dbf12fe05d3100c4db8541f5c93f496c3", "v1.2.3"])
def test_the_pin_rule_rejects_moving_or_short_refs(ref: str) -> None:
    assert not _SHA.fullmatch(ref)
