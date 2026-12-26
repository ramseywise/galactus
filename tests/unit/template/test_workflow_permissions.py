"""Workflows start read-only and checkouts do not keep the token (#74.1, #74.2)
and the CI workflows carry a dependency audit (#80.3)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
REPO_WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.yml"))
SCAFFOLD_WORKFLOWS = sorted((ROOT / "template" / "_scaffold" / ".github" / "workflows").glob("*"))
ALL = REPO_WORKFLOWS + SCAFFOLD_WORKFLOWS


@pytest.mark.parametrize("path", ALL, ids=lambda p: p.name)
def test_workflow_has_top_level_permissions(path: Path) -> None:
    assert re.search(r"^permissions:", path.read_text(), re.M), (
        f"{path.name}: add a top-level `permissions:` (contents: read by default)"
    )


@pytest.mark.parametrize("path", ALL, ids=lambda p: p.name)
def test_checkout_does_not_persist_credentials(path: Path) -> None:
    lines = path.read_text().splitlines()
    bad = []
    for i, line in enumerate(lines):
        if re.search(r"uses:\s*actions/checkout@", line):
            window = "\n".join(lines[i + 1 : i + 8])
            # the step's own `with:` block ends at the next list item
            step = re.split(r"\n\s*- ", window)[0]
            if "persist-credentials: false" not in step:
                bad.append(i + 1)
    assert bad == [], f"{path.name}: checkout at lines {bad} lacks persist-credentials: false"


def test_repo_ci_has_report_only_audit() -> None:
    text = (ROOT / ".github" / "workflows" / "ci.yml").read_text()
    assert re.search(r"pip-audit==\d", text), "ci.yml needs a pinned pip-audit step"
    assert re.search(r"audit:\n(?:.*\n)*?\s+continue-on-error: true", text)


def test_scaffold_ci_has_report_only_audit() -> None:
    text = (ROOT / "template" / "_scaffold" / ".github" / "workflows" / "ci.yml.jinja").read_text()
    assert re.search(r"pip-audit==\d", text), "scaffold ci needs a pinned pip-audit step"
    assert "npm audit --omit=dev" in text
    assert "continue-on-error: true" in text
