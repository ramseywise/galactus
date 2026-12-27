"""Third-party actions are pinned to a full commit (#74.5, #77.8).

A tag can be moved by whoever controls the action's repo; a 40-character commit cannot.
`actions/*` and local `./` paths are exempt. Galactus's own reusable workflow is not:
it is pinned to a commit like any other, but its comment names the pin rather than a
version, because no `v1` tag exists (see test_ci_workflow_pin.py).
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
WORKFLOWS = [
    *sorted((ROOT / ".github" / "workflows").glob("*.yml")),
    *sorted((ROOT / "template" / "_scaffold" / ".github" / "workflows").glob("*")),
]
_USES = re.compile(r"^\s*(?:-\s+)?uses:\s*(\S+)(.*)$")
_PINNED = re.compile(r"[\w.-]+/[\w./-]+@[0-9a-f]{40}")
_EXEMPT = ("actions/", "./")
_OWN = "ramseywise/galactus/"


def _third_party_uses() -> list[tuple[str, int, str, str]]:
    found = []
    for path in WORKFLOWS:
        for n, line in enumerate(path.read_text().splitlines(), 1):
            m = _USES.match(line)
            if m and not m.group(1).startswith(_EXEMPT):
                found.append((path.name, n, m.group(1), m.group(2)))
    return found


def test_there_are_third_party_actions_to_check() -> None:
    assert len(_third_party_uses()) >= 5


def test_third_party_actions_pin_a_full_commit_with_version_comment() -> None:
    bad = [
        f"{name}:{n} {ref}"
        for name, n, ref, rest in _third_party_uses()
        if not _PINNED.fullmatch(ref)
        or not re.search(r"#\s*\S" if ref.startswith(_OWN) else r"#\s*v\d", rest)
    ]
    assert bad == [], f"pin to a 40-hex commit with a trailing '# vN' comment: {bad}"
