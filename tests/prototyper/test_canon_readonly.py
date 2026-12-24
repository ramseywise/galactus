"""The agent reads canon and writes only to the run directory (spec § Harness)."""

import hashlib
import json
import os
import subprocess

from tests.prototyper.conftest import PRD_AGENT
from tests.prototyper.graph_helpers import APPROVE, ROOT, answer, run_cli, write_prd

CANON = (".claude/skills", ".claude/specs", "template", "copier.yaml")
IGNORED_DIRS = {"__pycache__", ".pytest_cache", ".git", ".venv", "node_modules", ".ruff_cache"}


def _tree_hash(paths=CANON) -> str:
    """SHA-256 over every file's relative path and bytes (a symlink by its target string)."""
    h = hashlib.sha256()
    for top in paths:
        base = ROOT / top
        files = [base] if base.is_file() else sorted(p for p in base.rglob("*") if not p.is_dir())
        for p in files:
            rel = p.relative_to(ROOT).as_posix()
            data = os.readlink(p).encode() if p.is_symlink() else p.read_bytes()
            h.update(f"{rel}\0{len(data)}\0".encode() + data)
    return h.hexdigest()


def _porcelain() -> str:
    return subprocess.run(
        ["git", "status", "--porcelain", "--", *CANON],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout


def _listing() -> set[str]:
    found = set()
    for dirpath, dirnames, filenames in os.walk(ROOT):
        dirnames[:] = [d for d in dirnames if d not in IGNORED_DIRS]
        for name in filenames:
            found.add(os.path.relpath(os.path.join(dirpath, name), ROOT))
    return found


def _full_run(tmp_path, fake_copier):
    prd = write_prd(tmp_path, PRD_AGENT)
    run_dir = tmp_path / "designs" / "my-prd-canon"  # a default-style directory, under tmp
    env = fake_copier.env()
    assert run_cli(["run", str(prd), "--dry-run", "--run-dir", str(run_dir)], env).code == 10
    args = ["resume", "--run-dir", str(run_dir), "--dry-run", "--decision"]
    assert run_cli([*args, json.dumps(answer(run_dir, APPROVE))], env).code == 10
    assert run_cli([*args, json.dumps(answer(run_dir, APPROVE))], env).code == 0
    return run_dir


def test_a_full_run_leaves_the_canon_paths_unchanged(tmp_path, fake_copier):
    before = (_porcelain(), _tree_hash())
    run_dir = _full_run(tmp_path, fake_copier)
    assert (run_dir / "scaffold").is_dir()
    assert (_porcelain(), _tree_hash()) == before


def test_a_full_run_creates_files_only_under_the_run_directory(tmp_path, fake_copier):
    before = _listing()
    run_dir = _full_run(tmp_path, fake_copier)
    assert (run_dir / "trace.jsonl").is_file()
    created = _listing() - before
    assert created == set(), sorted(created)[:10]
