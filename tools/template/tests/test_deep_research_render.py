"""include_deep_research renders (X1, step 8): off by default, on only where it can work.

Slow: each case is one real copier render; the on-render also runs the render's whole unit
suite in its own environment. `--vcs-ref HEAD` on a local template copies the work tree, so
uncommitted changes are rendered too. The RENDER_MATRIX membership test is not slow.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO_ROOT / "tools" / "template"))

from validate_paths import RENDER_MATRIX  # noqa: E402

RESEARCH_PATHS = (
    "core/research",
    "backend/src/agents/deep_research",
    "tests/unit/research",
    "tests/unit/agents/test_deep_research.py",
)

_BASE = [
    "-d",
    "project_name=TestProject",
    "-d",
    "scaffold_full_project=true",
    "-d",
    "primary_backend_language=python",
    "-d",
    "primary_chat_agent=lg_agent",
    "-d",
    "include_agent_reference_library=false",
    "-d",
    "global_skills_source=none",
    "-d",
    "enable_macos_notifications=false",
]
_ON = ["-d", "include_deep_research=true"]


def _copier(dst: Path, *data: str) -> subprocess.CompletedProcess[str]:
    argv = [
        sys.executable,
        "-m",
        "copier",
        "copy",
        "--vcs-ref",
        "HEAD",
        "--trust",
        "--defaults",
        "--overwrite",
        *_BASE,
        *data,
        str(REPO_ROOT),
        str(dst),
    ]
    return subprocess.run(argv, capture_output=True, text=True, cwd=REPO_ROOT)


def _render(dst: Path, *data: str) -> Path:
    result = _copier(dst, *data)
    assert result.returncode == 0, (result.stderr or result.stdout)[-800:]
    return dst


def _pytest_in(root: Path, *args: str) -> None:
    # The render carries its own dependencies, so it runs in its own environment.
    env = {k: v for k, v in os.environ.items() if k not in ("VIRTUAL_ENV", "UV_NO_SYNC")}
    result = subprocess.run(
        ["uv", "run", "pytest", *args, "-q", "-p", "no:cacheprovider"],
        cwd=root,
        capture_output=True,
        text=True,
        env=env,
    )
    assert result.returncode == 0, (result.stdout + result.stderr)[-2000:]


def _assert_validator_failure(result: subprocess.CompletedProcess[str]) -> None:
    assert result.returncode != 0
    assert "include_deep_research" in result.stderr + result.stdout


def test_render_matrix_includes_the_deep_research_profile() -> None:
    assert any(
        "include_deep_research=true" in flag for combo in RENDER_MATRIX for flag in combo["flags"]
    )


@pytest.mark.slow
def test_default_render_has_no_deep_research(tmp_path: Path) -> None:
    root = _render(tmp_path / "default")
    for rel in RESEARCH_PATHS:
        assert not (root / rel).exists(), rel
    assert not list(root.rglob("deep_research"))
    assert (root / "core").is_dir()


@pytest.mark.slow
def test_flag_on_render_has_the_loop_keeps_core_whole_and_passes_its_unit_suite(
    tmp_path: Path,
) -> None:
    root = _render(tmp_path / "on", *_ON)
    for rel in RESEARCH_PATHS:
        assert (root / rel).exists(), rel
    for kept in ("core/pipelines", "core/retrieval", "core/migrations"):
        assert (root / kept).is_dir(), kept
    # The whole unit suite, not only the new tests: the render must stay green as a whole.
    _pytest_in(root, "tests/unit")


@pytest.mark.slow
def test_flag_on_render_runs_the_render_only_tests(tmp_path: Path) -> None:
    root = _render(tmp_path / "on", *_ON)
    _pytest_in(
        root,
        "tests/unit/agents/test_deep_research.py",
        "-k",
        "build_refuses_without_price_fn or max_retries_zero or compiles",
    )


@pytest.mark.slow
@pytest.mark.parametrize(
    "extra",
    [["-d", "include_core_etl=false"], ["-d", "observability_provider=none"]],
    ids=["no_core_etl", "no_observability"],
)
def test_flag_on_without_its_requirements_fails_the_validator(
    tmp_path: Path, extra: list[str]
) -> None:
    _assert_validator_failure(_copier(tmp_path / "x", *_ON, *extra))
