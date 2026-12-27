"""The spend cap and the route guard ship with every chat app, and only with one (#78).

Slow: each case is one real copier render (about 4 s); the ones that run the render's own
tests sync and collect it, which takes longer. `--vcs-ref HEAD` on a local template copies
the work tree, so uncommitted changes are rendered too. CI lists this file in the
"Capability renders" step of ci.yml.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SRC = "backend/src"

_BASE = [
    "-d", "project_name=TestProject",
    "-d", "scaffold_full_project=true",
    "-d", "include_agent_reference_library=false",
    "-d", "global_skills_source=none",
    "-d", "enable_macos_notifications=false",
    "-d", "primary_backend_language=python",
]  # fmt: skip
_LG = ["-d", "primary_chat_agent=lg_agent"]
_NO_CHAT = ["-d", "primary_chat_agent=none", "-d", "include_rag_agent=false"]
_RAG_ONLY = ["-d", "primary_chat_agent=none", "-d", "include_rag_agent=true"]


def _render(dst: Path, *data: str) -> Path:
    argv = [
        sys.executable, "-m", "copier", "copy", "--vcs-ref", "HEAD", "--trust", "--defaults",
        "--overwrite", *_BASE, *data, str(REPO_ROOT), str(dst),
    ]  # fmt: skip
    result = subprocess.run(argv, capture_output=True, text=True, cwd=REPO_ROOT)
    assert result.returncode == 0, (result.stderr or result.stdout)[-800:]
    return dst


def _run_tests(root: Path, *paths: str) -> None:
    # The render carries its own dependencies, so it runs in its own environment.
    env = {k: v for k, v in os.environ.items() if k not in ("VIRTUAL_ENV", "UV_NO_SYNC")}
    result = subprocess.run(
        ["uv", "run", "pytest", *paths, "-q", "-p", "no:cacheprovider"],
        cwd=root, capture_output=True, text=True, env=env,
    )  # fmt: skip
    assert result.returncode == 0, (result.stdout + result.stderr)[-2000:]


def _has_spend(root: Path) -> bool:
    return (root / SRC / "spend" / "ledger.py").is_file() and (
        root / "tests/unit/spend/test_ledger.py"
    ).is_file()


def _has_no_spend(root: Path) -> bool:
    return not (root / SRC / "spend").exists() and not (root / "tests/unit/spend").exists()


@pytest.mark.slow
def test_lg_agent_render_has_the_ledger_and_its_tests_pass(tmp_path: Path) -> None:
    root = _render(tmp_path / "lg", *_LG)
    assert _has_spend(root)
    assert "SPEND_CAP_USD" in (root / ".env.example").read_text()
    assert (root / SRC / "agents" / "route_guard.py").is_file()
    assert (root / "tests/unit/routes/test_route_guards.py").is_file()
    _run_tests(root, "tests/unit/spend", "tests/unit/routes")


@pytest.mark.slow
def test_no_chat_app_render_has_no_ledger_and_no_route_enumeration_test(tmp_path: Path) -> None:
    root = _render(tmp_path / "none", *_NO_CHAT)
    assert _has_no_spend(root)
    assert not (root / "tests/unit/routes/test_route_guards.py").exists()


@pytest.mark.slow
def test_rag_only_render_has_the_ledger_and_the_route_guard_test(tmp_path: Path) -> None:
    root = _render(tmp_path / "rag", *_RAG_ONLY)
    assert _has_spend(root)
    assert (root / "tests/unit/routes/test_route_guards.py").is_file()
    _run_tests(root, "tests/unit/spend", "tests/unit/routes")


@pytest.mark.slow
def test_chat_app_without_core_etl_still_has_the_ledger(tmp_path: Path) -> None:
    root = _render(tmp_path / "noetl", *_LG, "-d", "include_core_etl=false")
    assert _has_spend(root)


def test_break_it_the_probe_sees_a_missing_ledger(tmp_path: Path) -> None:
    """The presence probes are not vacuous: an empty tree has no spend, a full one does."""
    assert _has_no_spend(tmp_path)
    assert not _has_spend(tmp_path)
    (tmp_path / SRC / "spend").mkdir(parents=True)
    (tmp_path / SRC / "spend" / "ledger.py").write_text("")
    (tmp_path / "tests/unit/spend").mkdir(parents=True)
    (tmp_path / "tests/unit/spend/test_ledger.py").write_text("")
    assert _has_spend(tmp_path)
    assert not _has_no_spend(tmp_path)
