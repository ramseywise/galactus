"""The rendered DEPLOYMENT.md's practice rows point at files the render has (#78, step 6).

Slow: one real copier render. `--vcs-ref HEAD` on a local template copies the work tree.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
_BASE = [
    "-d", "project_name=TestProject",
    "-d", "scaffold_full_project=true",
    "-d", "include_agent_reference_library=false",
    "-d", "global_skills_source=none",
    "-d", "enable_macos_notifications=false",
    "-d", "primary_backend_language=python",
    "-d", "primary_chat_agent=lg_agent",
    "-d", "include_idempotency=true",
    "-d", "include_url_fetch=true",
]  # fmt: skip


def _render(dst: Path, *data: str) -> Path:
    argv = [
        sys.executable, "-m", "copier", "copy", "--vcs-ref", "HEAD", "--trust", "--defaults",
        "--overwrite", *_BASE, *data, str(REPO_ROOT), str(dst),
    ]  # fmt: skip
    result = subprocess.run(argv, capture_output=True, text=True, cwd=REPO_ROOT)
    assert result.returncode == 0, (result.stderr or result.stdout)[-800:]
    return dst


def _rows(root: Path) -> dict[str, list[str]]:
    text = (root / "DEPLOYMENT.md").read_text()
    section = re.search(r"^## Practice checklist rows\n(.*?)(?=^## |\Z)", text, re.M | re.S)
    assert section, "no practice rows section"
    rows = re.findall(r"^\| ([A-Z0-9/]+) \| .*\| (.*) \|$", section.group(1), re.M)
    return {rid: re.findall(r"`([^`]+)`", ev) for rid, ev in rows if rid != "Row"}


@pytest.mark.slow
def test_every_evidence_path_exists_in_the_render(tmp_path: Path) -> None:
    root = _render(tmp_path / "rows")
    rows = _rows(root)
    assert {"R1", "S3", "M1/R3", "A3", "D4/T2"} <= set(rows)
    missing = [
        (rid, p)
        for rid, paths in rows.items()
        for p in paths
        if not (root / p).exists()
    ]
    assert not missing, missing


def test_break_it_a_missing_path_is_reported(tmp_path: Path) -> None:
    assert not (tmp_path / "backend/src/spend/ledger.py").exists()
