"""Step 5 of .claude/docs/plans/2026-12-27-scaffold-slice-b-manifest-command.md: the files
scaffold_run.py copies for the fixture design import on their own. One real render."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools" / "template"))

import scaffold_run  # noqa: E402
from manifest import load_design, load_profile  # noqa: E402
from skeleton_import import expected_imports, import_skeleton  # noqa: E402

FIXTURE = ROOT / "tools" / "template" / "tests" / "fixtures" / "scaffold_design.yaml"
EXPECTED = expected_imports(load_design(FIXTURE)["components"], load_profile())


@pytest.fixture(scope="module")
def skeleton(tmp_path_factory: pytest.TempPathFactory) -> Path:
    tmp = tmp_path_factory.mktemp("skeleton")
    # A clone is the committed template, so uncommitted work under template/ cannot make
    # the command refuse here.
    root, dest = tmp / "repo", tmp / "run"
    subprocess.run(["git", "clone", "--quiet", "--shared", str(ROOT), str(root)], check=True)
    argv = ["--design", str(FIXTURE), "--dest", str(dest), "--root", str(root)]
    assert scaffold_run.main(argv) == 0
    return dest


def test_the_fixture_skeleton_imports_from_the_run(skeleton: Path) -> None:
    assert len(EXPECTED) > 0
    assert import_skeleton(skeleton, EXPECTED) == EXPECTED


def test_k3_a_module_found_outside_the_run_is_refused(skeleton: Path) -> None:
    # `json` imports cleanly, but from the standard library, not from <dest>/src: a module
    # the run does not hold must not count as one of its own.
    with pytest.raises(RuntimeError, match=r"json was imported from .* not from under"):
        import_skeleton(skeleton, ["json"])


def test_k2_a_broken_import_in_a_copied_file_is_seen(skeleton: Path, tmp_path: Path) -> None:
    copy = tmp_path / "run"
    shutil.copytree(skeleton, copy)
    target = copy / "src" / "observability" / "tracing.py"
    target.write_text(target.read_text() + "\nimport no_such_module_k2\n")
    with pytest.raises(RuntimeError, match="no_such_module_k2"):
        import_skeleton(copy, EXPECTED)
