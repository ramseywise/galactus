"""The env-example scans run clean in a real render (#98).

Slow: each case is one copier render; the Python ones sync and run the render's own test.
CI lists this file in the "Capability renders" step of ci.yml.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
TEST = "tests/unit/test_env_example_documented.py"

_BASE = [
    "-d", "project_name=TestProject",
    "-d", "scaffold_full_project=true",
    "-d", "include_agent_reference_library=false",
    "-d", "global_skills_source=none",
    "-d", "enable_macos_notifications=false",
]  # fmt: skip
_PY = ["-d", "primary_backend_language=python"]


def _render(dst: Path, *data: str) -> Path:
    argv = [
        sys.executable, "-m", "copier", "copy", "--vcs-ref", "HEAD", "--trust", "--defaults",
        "--overwrite", *_BASE, *data, str(REPO_ROOT), str(dst),
    ]  # fmt: skip
    result = subprocess.run(argv, capture_output=True, text=True, cwd=REPO_ROOT)
    assert result.returncode == 0, (result.stderr or result.stdout)[-800:]
    return dst


def _run(root: Path, *paths: str) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if k not in ("VIRTUAL_ENV", "UV_NO_SYNC")}
    return subprocess.run(
        ["uv", "run", "pytest", *paths, "-q", "-p", "no:cacheprovider"],
        cwd=root, capture_output=True, text=True, env=env,
    )  # fmt: skip


@pytest.mark.slow
@pytest.mark.parametrize(
    "label, data",
    [
        ("lg", [*_PY, "-d", "primary_chat_agent=lg_agent"]),
        ("rag-only", [*_PY, "-d", "primary_chat_agent=none", "-d", "include_rag_agent=true"]),
        ("adk", [*_PY, "-d", "primary_chat_agent=adk_agent"]),
        ("both", [*_PY, "-d", "primary_chat_agent=both"]),
    ],
)
def test_python_scan_passes_in_each_chat_shape(tmp_path: Path, label: str, data: list[str]) -> None:
    root = _render(tmp_path / label, *data)
    assert (root / TEST).is_file()
    result = _run(root, TEST)
    assert result.returncode == 0, (result.stdout + result.stderr)[-2000:]


@pytest.mark.slow
def test_python_scan_fails_when_a_documented_variable_is_removed(tmp_path: Path) -> None:
    """Break-it in the render: drop one entry from .env.example and the scan names it."""
    root = _render(tmp_path / "break", *_PY, "-d", "primary_chat_agent=lg_agent")
    example = root / ".env.example"
    lines = [
        ln for ln in example.read_text().splitlines() if not ln.startswith("# MAX_INPUT_CHARS=")
    ]
    example.write_text("\n".join(lines) + "\n")
    result = _run(root, TEST)
    assert result.returncode != 0
    assert "MAX_INPUT_CHARS" in result.stdout


@pytest.mark.slow
def test_no_chat_app_has_no_python_scan(tmp_path: Path) -> None:
    root = _render(
        tmp_path / "none", *_PY, "-d", "primary_chat_agent=none", "-d", "include_rag_agent=false"
    )
    assert not (root / TEST).exists()


@pytest.mark.slow
def test_ts_backend_carries_the_ts_twin(tmp_path: Path) -> None:
    root = _render(tmp_path / "ts", "-d", "primary_backend_language=typescript")
    assert list(root.rglob("src/__tests__/envExample.test.ts"))
    assert not (root / TEST).exists()
