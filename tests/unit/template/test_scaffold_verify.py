"""Tests for tools/template/scaffold_verify.py.

This module is the layer of the guard that runs in CI: it scaffolds the fixture design and
verifies it. Plan: .claude/docs/plans/2027-01-02-scaffold-lock-write-guard.md, step 2.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
TOOLS = ROOT / "tools" / "template"
sys.path.insert(0, str(TOOLS))

import scaffold_run  # noqa: E402
import scaffold_verify  # noqa: E402

DESIGN = TOOLS / "tests" / "fixtures" / "scaffold_design.yaml"
LOCK = scaffold_run.LOCK_NAME
SETTINGS = "src/agents/assistant/settings.py"
TRACING = "src/observability/tracing.py"
SUPPORT = "src/observability/settings.py"


@pytest.fixture(scope="module")
def scaffolded(tmp_path_factory: pytest.TempPathFactory) -> Path:
    tmp = tmp_path_factory.mktemp("verify")
    root, dest = tmp / "repo", tmp / "run"
    subprocess.run(["git", "clone", "--quiet", "--shared", str(ROOT), str(root)], check=True)
    argv = ["--design", str(DESIGN), "--dest", str(dest), "--root", str(root)]
    assert scaffold_run.main(argv) == 0
    return dest


@pytest.fixture
def run(scaffolded: Path, tmp_path: Path) -> Path:
    dest = tmp_path / "a" / "run"
    shutil.copytree(scaffolded, dest)
    return dest


def verify(*argv: object) -> int:
    return scaffold_verify.main([str(a) for a in argv])


def edit(path: Path, old: str, new: str) -> None:
    text = path.read_text()
    assert old in text
    path.write_text(text.replace(old, new, 1))


def rewrite_lock(run: Path, change) -> None:
    data = json.loads((run / LOCK).read_text())
    change(data)
    (run / LOCK).write_text(json.dumps(data))


def test_a_clean_run_holds(run: Path) -> None:
    assert verify(run) == 0


def test_a_changed_render_file_is_named(run: Path, capsys) -> None:
    (run / TRACING).write_text("# mine\n")
    assert verify(run) == 1
    assert TRACING in capsys.readouterr().err


def test_every_problem_is_named(run: Path, capsys) -> None:
    (run / TRACING).unlink()
    (run / SUPPORT).write_text("# mine\n")
    assert verify(run) == 1
    err = capsys.readouterr().err
    assert f"{TRACING}: missing" in err
    assert f"{SUPPORT}: changed" in err


def test_a_symlinked_file_is_named(run: Path, tmp_path: Path, capsys) -> None:
    copy = tmp_path / "copy.py"
    shutil.copy(run / TRACING, copy)
    (run / TRACING).unlink()
    (run / TRACING).symlink_to(copy)
    assert verify(run) == 1
    assert f"{TRACING}: symlinked" in capsys.readouterr().err


def test_an_edit_inside_a_seam_holds(run: Path) -> None:
    edit(run / SETTINGS, "class Settings(BaseSettings):", "class Settings(BaseSettings):\n    x = 1")
    assert verify(run) == 0


def test_a_changed_import_in_an_adapt_file_is_named(run: Path, capsys) -> None:
    edit(run / SETTINGS, "from __future__", "import socket\nfrom __future__")
    assert verify(run) == 1
    assert f"{SETTINGS}: changed outside its seams" in capsys.readouterr().err


def test_a_non_python_adapt_file_is_reported_not_checked(run: Path, capsys) -> None:
    (run / "prompt.yaml").write_text("a: 1\n")

    def add(data: dict) -> None:
        entry = next(f for f in data["files"] if f["path"] == SETTINGS)
        data["files"].append({**entry, "path": "prompt.yaml", "frozen_sha256": None})

    rewrite_lock(run, add)
    assert verify(run) == 0
    assert "seams not checked" in capsys.readouterr().out


def truncated(run: Path) -> None:
    (run / LOCK).write_bytes((run / LOCK).read_bytes()[:40])


def incomplete(run: Path) -> None:
    rewrite_lock(run, lambda data: data.update(state="incomplete"))


def old_lock(run: Path) -> None:
    rewrite_lock(run, lambda data: [f.pop("frozen_sha256") for f in data["files"]])


def no_lock(run: Path) -> None:
    (run / LOCK).unlink()


def unparsable(run: Path) -> None:
    (run / SETTINGS).write_text("class (:\n")


@pytest.mark.parametrize(
    ("damage", "message"),
    [
        (truncated, "cannot be read as a lock"),
        (incomplete, "incomplete"),
        (old_lock, "scaffold into a new destination"),
        (no_lock, f"no {LOCK}"),
        (unparsable, "cannot be parsed"),
    ],
)
def test_what_cannot_be_checked_exits_2(run: Path, capsys, damage, message: str) -> None:
    damage(run)
    assert verify(run) == 2
    assert message in capsys.readouterr().err


def test_all_with_no_lock_says_nothing_was_checked(tmp_path: Path, capsys) -> None:
    assert verify("--all", tmp_path) == 2
    assert f"nothing checked: no {LOCK} under {tmp_path}" in capsys.readouterr().err


def test_all_with_a_missing_root_exits_2(tmp_path: Path) -> None:
    assert verify("--all", tmp_path / "gone") == 2


def test_all_finds_a_nested_run(run: Path, tmp_path: Path, capsys) -> None:
    assert verify("--all", tmp_path) == 0
    assert "checked 1 run(s)" in capsys.readouterr().out
    (run / TRACING).write_text("# mine\n")
    assert verify("--all", tmp_path) == 1


def test_every_profile_path_is_python() -> None:
    """A non-Python template file would not have its seams checked: Open Question 2."""
    capabilities = yaml.safe_load(scaffold_run.PROFILE_PATH.read_text())["capabilities"]
    paths = [
        path
        for entry in capabilities.values()
        for key in ("template_paths", "support_paths")
        for path in entry.get(key, [])
    ]
    assert paths
    assert [p for p in paths if not p.endswith((".py", ".py.jinja"))] == []
