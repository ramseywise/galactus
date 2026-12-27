"""include_url_fetch keeps core/outbound on a shape without the ETL core (#78, S3).

Slow: each case is one real copier render; the one that runs the render's own tests
syncs and collects it. `--vcs-ref HEAD` on a local template copies the work tree, so
uncommitted changes render too. CI lists this file in the "Capability renders" step.
"""

from __future__ import annotations

import os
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
    "-d", "include_core_etl=false",
]  # fmt: skip
_ETL_PACKAGES = ("pipelines", "research", "retrieval", "sources", "migrations")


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
def test_flag_on_without_etl_keeps_only_outbound_and_its_tests_pass(tmp_path: Path) -> None:
    root = _render(tmp_path / "fetch", "-d", "include_url_fetch=true")
    core = root / "core"
    assert (core / "outbound" / "fetch.py").is_file()
    assert (core / "__init__.py").is_file()
    for pkg in _ETL_PACKAGES:
        assert not (core / pkg).exists(), pkg
    assert (root / "tests/unit/outbound").is_dir()
    for gone in ("core", "sources", "retrieval", "migrations"):
        assert not (root / "tests/unit" / gone).exists(), gone
    pyproject = (root / "pyproject.toml").read_text()
    assert '"httpx>=' in pyproject and '"httpcore>=' in pyproject
    _run_tests(root, "tests/unit/outbound")


@pytest.mark.slow
def test_flag_off_without_etl_has_no_core(tmp_path: Path) -> None:
    root = _render(tmp_path / "nofetch")
    assert not (root / "core").exists()
    assert not (root / "tests/unit/outbound").exists()
    assert '"httpcore>=' not in (root / "pyproject.toml").read_text()


def test_break_it_the_probe_sees_a_leftover_etl_package(tmp_path: Path) -> None:
    """The absence probe is not vacuous: a leftover core/sources is found."""
    (tmp_path / "core" / "sources").mkdir(parents=True)
    leftovers = [p for p in _ETL_PACKAGES if (tmp_path / "core" / p).exists()]
    assert leftovers == ["sources"]
