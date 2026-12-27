"""include_idempotency ships the claim module and its tests, and only when asked (#78, R1).

Slow: each case is one real copier render; the one that runs the render's own tests syncs
and collects it. `--vcs-ref HEAD` on a local template copies the work tree, so uncommitted
changes render too. CI lists this file in the "Capability renders" step of ci.yml.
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
    "-d", "primary_chat_agent=lg_agent",
]  # fmt: skip


def _render(dst: Path, *data: str) -> Path:
    argv = [
        sys.executable, "-m", "copier", "copy", "--vcs-ref", "HEAD", "--trust", "--defaults",
        "--overwrite", *_BASE, *data, str(REPO_ROOT), str(dst),
    ]  # fmt: skip
    result = subprocess.run(argv, capture_output=True, text=True, cwd=REPO_ROOT)
    assert result.returncode == 0, (result.stderr or result.stdout)[-800:]
    return dst


def _run_tests(root: Path, *paths: str) -> None:
    env = {k: v for k, v in os.environ.items() if k not in ("VIRTUAL_ENV", "UV_NO_SYNC")}
    result = subprocess.run(
        ["uv", "run", "pytest", *paths, "-q", "-p", "no:cacheprovider"],
        cwd=root, capture_output=True, text=True, env=env,
    )  # fmt: skip
    assert result.returncode == 0, (result.stdout + result.stderr)[-2000:]


@pytest.mark.slow
def test_flag_on_has_the_module_its_tests_and_they_pass(tmp_path: Path) -> None:
    root = _render(tmp_path / "on", "-d", "include_idempotency=true")
    assert (root / SRC / "idempotency" / "claims.py").is_file()
    assert (root / "tests/unit/idempotency/test_claims.py").is_file()
    assert "IDEMPOTENCY_STALE_S" in (root / ".env.example").read_text()
    # the env-example test runs here too: the new variables must stay documented
    _run_tests(
        root, "tests/unit/idempotency", "tests/unit/spend", "tests/unit/test_env_example_documented.py"
    )


@pytest.mark.slow
def test_flag_off_has_no_module_no_tests_no_variables(tmp_path: Path) -> None:
    root = _render(tmp_path / "off")
    assert not (root / SRC / "idempotency").exists()
    assert not (root / "tests/unit/idempotency").exists()
    assert "IDEMPOTENCY" not in (root / ".env.example").read_text()


def test_break_it_the_probe_sees_a_leftover_module(tmp_path: Path) -> None:
    (tmp_path / SRC / "idempotency").mkdir(parents=True)
    assert (tmp_path / SRC / "idempotency").exists()
