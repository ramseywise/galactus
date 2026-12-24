"""Nothing under runs/ is tracked unless .gitignore publishes it by name.

runs/ is local by default (see .gitignore "Runs: local by default, published by name").
A file that was added before its run was on the list, or added with `git add -f`, stays
tracked and public even though .gitignore says it should not be. Case-study data under
any `data/` directory is never tracked, apart from `.gitkeep`.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]

pytestmark = pytest.mark.skipif(
    shutil.which("git") is None or not (REPO_ROOT / ".git").exists(),
    reason="needs a git checkout",
)


def _git(*args: str) -> list[str]:
    out = subprocess.run(
        ["git", "-C", str(REPO_ROOT), *args], capture_output=True, text=True, check=True
    ).stdout
    return [line for line in out.splitlines() if line]


def test_no_tracked_file_under_runs_is_ignored() -> None:
    tracked_but_ignored = _git("ls-files", "-ci", "--exclude-standard", "--", "runs")
    assert tracked_but_ignored == [], (
        "tracked under runs/ but not published by .gitignore; untrack with "
        f"`git rm --cached` or add the run to the list: {tracked_but_ignored[:10]}"
    )


def test_no_case_study_data_is_tracked() -> None:
    data = [
        p for p in _git("ls-files", "--", "runs") if "/data/" in p and not p.endswith("/.gitkeep")
    ]
    assert data == [], f"case-study data tracked under runs/: {data[:10]}"
