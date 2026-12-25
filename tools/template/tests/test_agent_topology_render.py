"""agent_topology renders: default equals today, supervisor adds a package and runs its tests,
and a non-LangGraph agent with supervisor fails the render.

Slow: each case is one real copier render (about 4 s). `--vcs-ref HEAD` on a local
template copies the work tree, so uncommitted and untracked changes are rendered too
(copier's `_clone_local`), not only the last commit. The RENDER_MATRIX membership test
is not slow.
"""

from __future__ import annotations

import hashlib
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO_ROOT / "tools" / "template"))

from render_diff import listing_for_tree  # noqa: E402
from validate_paths import RENDER_MATRIX  # noqa: E402

FIXTURE = Path(__file__).parent / "fixtures" / "graph_default.sha256"
GRAPH = "backend/src/agents/assistant/graph.py"

_BASE = [
    "-d",
    "project_name=TestProject",
    "-d",
    "scaffold_full_project=true",
    "-d",
    "include_agent_reference_library=false",
    "-d",
    "global_skills_source=none",
    "-d",
    "enable_macos_notifications=false",
]
_PY_LG = ["-d", "primary_backend_language=python", "-d", "primary_chat_agent=lg_agent"]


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


def test_render_matrix_includes_the_supervisor_profile() -> None:
    assert any(
        "agent_topology=supervisor" in flag for combo in RENDER_MATRIX for flag in combo["flags"]
    )


@pytest.mark.slow
def test_default_render_is_byte_identical_to_explicit_single(tmp_path: Path) -> None:
    default = _render(tmp_path / "default", *_PY_LG)
    single = _render(tmp_path / "single", *_PY_LG, "-d", "agent_topology=single")
    assert listing_for_tree(default) == listing_for_tree(single)


@pytest.mark.slow
def test_default_render_has_no_supervisor_files_or_text(tmp_path: Path) -> None:
    root = _render(tmp_path / "default", *_PY_LG)
    assert not [p for p in root.rglob("*") if "supervisor" in p.name]
    assert "supervisor" not in (root / GRAPH).read_text()


@pytest.mark.slow
def test_default_graph_py_has_the_pre_change_bytes(tmp_path: Path) -> None:
    root = _render(tmp_path / "default", *_PY_LG)
    expected = FIXTURE.read_text().strip()
    assert hashlib.sha256((root / GRAPH).read_bytes()).hexdigest() == expected


@pytest.mark.slow
def test_supervisor_render_has_the_package_and_runs_its_tests(tmp_path: Path) -> None:
    root = _render(tmp_path / "sup", *_PY_LG, "-d", "agent_topology=supervisor")
    pkg = root / "backend/src/agents/assistant/supervisor"
    for name in ("graph.py", "handoff.py", "tools.py", "state.py"):
        assert (pkg / name).is_file()
    assert (root / "tests/unit/agents/test_supervisor.py").is_file()
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "tests/unit/agents/test_supervisor.py",
            "-q",
            "-p",
            "no:cacheprovider",
        ],
        cwd=root,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout[-1500:]


def _assert_fails(result: subprocess.CompletedProcess[str]) -> None:
    assert result.returncode != 0
    text = result.stderr + result.stdout
    assert "agent_topology" in text and "lg_agent" in text


@pytest.mark.slow
def test_supervisor_with_adk_fails_the_render(tmp_path: Path) -> None:
    _assert_fails(
        _copier(
            tmp_path / "x",
            "-d",
            "primary_backend_language=python",
            "-d",
            "primary_chat_agent=adk_agent",
            "-d",
            "agent_topology=supervisor",
        )
    )


@pytest.mark.slow
def test_supervisor_with_typescript_only_fails_the_render(tmp_path: Path) -> None:
    _assert_fails(
        _copier(
            tmp_path / "x",
            "-d",
            "primary_backend_language=typescript",
            "-d",
            "ts_agent_framework=vercel_ai_sdk",
            "-d",
            "agent_topology=supervisor",
        )
    )


@pytest.mark.slow
def test_supervisor_with_both_frameworks_fails_the_render(tmp_path: Path) -> None:
    _assert_fails(
        _copier(
            tmp_path / "x",
            "-d",
            "primary_backend_language=python",
            "-d",
            "primary_chat_agent=both",
            "-d",
            "agent_topology=supervisor",
        )
    )


@pytest.mark.slow
def test_supervisor_with_both_languages_renders_and_keeps_the_ts_agent_single(
    tmp_path: Path,
) -> None:
    root = _render(
        tmp_path / "both",
        "-d",
        "primary_backend_language=both",
        "-d",
        "primary_chat_agent=lg_agent",
        "-d",
        "ts_agent_framework=vercel_ai_sdk",
        "-d",
        "agent_topology=supervisor",
    )
    hits = [p.relative_to(root).as_posix() for p in root.rglob("*") if "supervisor" in p.name]
    allowed = ("backend/src/agents/assistant/", "tests/unit/agents/")
    assert hits and all(p.startswith(allowed) for p in hits), hits
    assert (root / "backend/src/agents/assistant/supervisor/graph.py").is_file()
