"""Generated projects call galactus's reusable workflows at a tag, never at a branch.

A branch ref (`@main`) moves with every push, so one bad push to galactus breaks the CI of
every generated project at once. A tag only moves when it is cut again on purpose.
"""

from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
SCAFFOLD_WORKFLOWS = REPO_ROOT / "template" / "_scaffold" / ".github" / "workflows"

_USES_GALACTUS = re.compile(r"uses:\s*ramseywise/galactus/[^@\s]+@(\S+)")
_TAG = re.compile(r"v\d+(\.\d+){0,2}")


def test_scaffold_workflows_pin_galactus_to_a_tag() -> None:
    refs = {
        path.name: ref
        for path in SCAFFOLD_WORKFLOWS.glob("*.y*ml*")
        for ref in _USES_GALACTUS.findall(path.read_text())
    }
    assert refs, f"no reusable galactus workflow call found in {SCAFFOLD_WORKFLOWS}"
    not_tags = {name: ref for name, ref in refs.items() if not _TAG.fullmatch(ref)}
    assert not_tags == {}, f"pin to a version tag such as @v1, not a branch: {not_tags}"
