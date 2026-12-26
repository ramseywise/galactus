"""include_long_term_memory renders (A5, step 5): off by default and byte-for-byte unchanged,
on only where it can work, and rejected everywhere else.

Slow: each case is one real copier render; the ones that run the agent tests inside the
render take longer. `--vcs-ref HEAD` on a local template copies the work tree, so
uncommitted changes are rendered too. The RENDER_MATRIX membership test is not slow.
"""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO_ROOT / "tools" / "template"))

from validate_paths import RENDER_MATRIX  # noqa: E402

FIXTURES = Path(__file__).parent / "fixtures"
AGENT = "backend/src/agents/assistant"
GRAPH = f"{AGENT}/graph.py"
STATE = f"{AGENT}/state.py"
MEMORY_FILES = (
    f"{AGENT}/memory.py",
    f"{AGENT}/nodes/memory.py",
    "tests/unit/agents/test_memory.py",
)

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
_MEM = [
    *_PY_LG,
    "-d",
    "agent_topology=single",
    "-d",
    "frontend_backend_topology=split_service",
    "-d",
    "include_long_term_memory=true",
]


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


def _run_agent_tests(root: Path) -> None:
    env = {k: v for k, v in os.environ.items() if k not in ("VIRTUAL_ENV", "UV_NO_SYNC")}
    result = subprocess.run(
        ["uv", "run", "pytest", "tests/unit/agents", "-q", "-p", "no:cacheprovider"],
        cwd=root,
        capture_output=True,
        text=True,
        env=env,
    )
    assert result.returncode == 0, (result.stdout + result.stderr)[-2000:]


def _has_all(root: Path) -> bool:
    return all((root / rel).is_file() for rel in MEMORY_FILES)


def _has_none(root: Path) -> bool:
    return not any((root / rel).exists() for rel in MEMORY_FILES)


def _assert_validator_failure(result: subprocess.CompletedProcess[str]) -> None:
    assert result.returncode != 0
    text = result.stderr + result.stdout
    assert "include_long_term_memory" in text and "split_service" in text


def _sha(root: Path, rel: str) -> str:
    return hashlib.sha256((root / rel).read_bytes()).hexdigest()


def test_render_matrix_includes_the_long_term_memory_profile() -> None:
    assert any(
        "include_long_term_memory=true" in flag
        for combo in RENDER_MATRIX
        for flag in combo["flags"]
    )


@pytest.mark.slow
def test_case1_default_render_has_no_memory_and_the_pre_change_bytes(tmp_path: Path) -> None:
    root = _render(tmp_path / "default", *_PY_LG)
    assert _has_none(root)
    assert _sha(root, GRAPH) == (FIXTURES / "graph_default.sha256").read_text().strip()
    assert _sha(root, STATE) == (FIXTURES / "state_default.sha256").read_text().strip()
    settings = (root / f"{AGENT}/settings.py").read_text()
    assert 'lg_checkpointer: str = "memory"' in settings
    assert "memory_" not in settings
    assert '"langgraph>=0.2.60"' in (root / "pyproject.toml").read_text()
    # The older free-text agent_memory answer alone must not render the memory files.
    only = _render(tmp_path / "long-term-answer", *_PY_LG, "-d", "agent_memory=long_term")
    assert _has_none(only)


@pytest.mark.slow
def test_case2_flag_on_gate_off_runs_its_agent_tests(tmp_path: Path) -> None:
    root = _render(tmp_path / "mem", *_MEM)
    assert _has_all(root)
    assert "store=get_store()" in (root / GRAPH).read_text()
    pyproject = (root / "pyproject.toml").read_text()
    assert '"langgraph>=1.2,<2"' in pyproject
    assert "langgraph-checkpoint-sqlite" not in pyproject
    _run_agent_tests(root)


@pytest.mark.slow
def test_case3_flag_on_gate_on_extracts_before_the_approval_edges(tmp_path: Path) -> None:
    root = _render(tmp_path / "both", *_MEM, "-d", "include_approval_gate=true")
    assert _has_all(root)
    graph = (root / GRAPH).read_text()
    assert "extract_memory" in graph and "request_approval" in graph
    assert "langgraph-checkpoint-sqlite" in (root / "pyproject.toml").read_text()
    _run_agent_tests(root)


@pytest.mark.slow
def test_case4_supervisor_or_non_split_with_the_flag_fails(tmp_path: Path) -> None:
    _assert_validator_failure(
        _copier(
            tmp_path / "sup",
            *_PY_LG,
            "-d",
            "agent_topology=supervisor",
            "-d",
            "frontend_backend_topology=split_service",
            "-d",
            "include_long_term_memory=true",
        )
    )
    _assert_validator_failure(
        _copier(
            tmp_path / "single",
            *_PY_LG,
            "-d",
            "frontend_backend_topology=single",
            "-d",
            "include_long_term_memory=true",
        )
    )


@pytest.mark.slow
def test_case5_the_store_factory_warns_that_the_default_is_not_durable(tmp_path: Path) -> None:
    root = _render(tmp_path / "warn", *_MEM)
    source = (root / f"{AGENT}/memory.py").read_text()
    assert "memory.store_not_durable" in source
