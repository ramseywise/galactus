"""include_approval_gate renders (A4, step 7): off by default and byte-for-byte unchanged,
on only where it can work, and rejected everywhere else.

Slow: each case is one real copier render (about 4 s); the ones that run the agent tests
inside the render take longer. `--vcs-ref HEAD` on a local template copies the work tree,
so uncommitted changes are rendered too. The RENDER_MATRIX membership test is not slow.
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

FIXTURE = Path(__file__).parent / "fixtures" / "graph_default.sha256"
AGENT = "backend/src/agents/assistant"
GRAPH = f"{AGENT}/graph.py"
GATE_FILES = (
    f"{AGENT}/approvals.py",
    f"{AGENT}/nodes/approval.py",
    "tests/unit/agents/test_approval_gate.py",
    "tests/unit/agents/test_approval_routes.py",
    "tests/unit/agents/test_checkpointer.py",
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
_GATE = [
    *_PY_LG,
    "-d",
    "agent_topology=single",
    "-d",
    "frontend_backend_topology=split_service",
    "-d",
    "include_approval_gate=true",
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
    # The render carries its own dependencies (jwt for middleware, the sqlite saver), so
    # it runs in its own environment, not this repo's.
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
    return all((root / rel).is_file() for rel in GATE_FILES)


def _has_none(root: Path) -> bool:
    return not any((root / rel).exists() for rel in GATE_FILES) and not list(
        root.rglob("approvals.py")
    )


def _assert_validator_failure(result: subprocess.CompletedProcess[str]) -> None:
    assert result.returncode != 0
    text = result.stderr + result.stdout
    assert "include_approval_gate" in text and "split_service" in text


def test_render_matrix_includes_the_approval_gate_profile() -> None:
    assert any(
        "include_approval_gate=true" in flag for combo in RENDER_MATRIX for flag in combo["flags"]
    )


@pytest.mark.slow
def test_row1_default_render_has_no_gate_and_the_pre_change_bytes(tmp_path: Path) -> None:
    root = _render(tmp_path / "default", *_PY_LG)
    assert _has_none(root)
    assert hashlib.sha256((root / GRAPH).read_bytes()).hexdigest() == FIXTURE.read_text().strip()
    assert 'lg_checkpointer: str = "memory"' in (root / f"{AGENT}/settings.py").read_text()
    pyproject = (root / "pyproject.toml").read_text()
    assert "langgraph-checkpoint-sqlite" not in pyproject
    assert '"langgraph>=0.2.60"' in pyproject


@pytest.mark.slow
def test_row2_default_profile_gate_on_runs_its_agent_tests(tmp_path: Path) -> None:
    root = _render(tmp_path / "gate", *_GATE)
    assert _has_all(root)
    assert "request_approval" in (root / GRAPH).read_text()
    assert 'lg_checkpointer: str = "sqlite"' in (root / f"{AGENT}/settings.py").read_text()
    pyproject = (root / "pyproject.toml").read_text()
    assert '"langgraph>=1.2,<2"' in pyproject and "langgraph-checkpoint-sqlite" in pyproject
    _run_agent_tests(root)


@pytest.mark.slow
def test_row3_with_the_rag_agent_the_rag_checkpointer_is_untouched(tmp_path: Path) -> None:
    root = _render(tmp_path / "rag-agent", *_GATE, "-d", "include_rag_agent=true")
    assert _has_all(root)
    template = (
        REPO_ROOT
        / "template/_scaffold/{{ py_project_root }}/{{ ai_source_root }}/agents/rag_agent"
        / "checkpointer.py"
    )
    assert (root / f"{AGENT.rsplit('/', 1)[0]}/rag_agent/checkpointer.py").read_bytes() == (
        template.read_bytes()
    )
    _run_agent_tests(root)


@pytest.mark.slow
def test_row4_without_observability_the_app_still_compiles_and_lints(tmp_path: Path) -> None:
    root = _render(tmp_path / "no-obs", *_GATE, "-d", "observability_provider=none")
    assert _has_all(root)
    main = root / f"{AGENT}/main.py"
    compiled = subprocess.run([sys.executable, "-m", "py_compile", str(main)], capture_output=True)
    assert compiled.returncode == 0, compiled.stderr
    linted = subprocess.run(
        [sys.executable, "-m", "ruff", "check", str(main)], capture_output=True, text=True
    )
    assert linted.returncode == 0, linted.stdout[-800:]


@pytest.mark.slow
def test_row5_corpus_pipeline_gets_the_gate_after_retrieve(tmp_path: Path) -> None:
    root = _render(tmp_path / "rag", *_GATE, "-d", "project_type=rag")
    assert _has_all(root)
    graph = (root / GRAPH).read_text()
    assert '"retrieve"' in graph and '"request_approval"' in graph
    _run_agent_tests(root)


@pytest.mark.slow
def test_row6_supervisor_with_the_gate_fails_and_without_it_renders(tmp_path: Path) -> None:
    gated = _copier(
        tmp_path / "x",
        *_PY_LG,
        "-d",
        "agent_topology=supervisor",
        "-d",
        "frontend_backend_topology=split_service",
        "-d",
        "include_approval_gate=true",
    )
    _assert_validator_failure(gated)
    root = _render(tmp_path / "sup", *_PY_LG, "-d", "agent_topology=supervisor")
    assert "from .supervisor.graph import build_graph" in (root / GRAPH).read_text()
    assert _has_none(root)


@pytest.mark.slow
def test_row7a_a_non_split_topology_fails_the_render(tmp_path: Path) -> None:
    _assert_validator_failure(
        _copier(
            tmp_path / "x",
            *_PY_LG,
            "-d",
            "frontend_backend_topology=single",
            "-d",
            "include_approval_gate=true",
        )
    )


@pytest.mark.slow
@pytest.mark.parametrize("agent", ["adk_agent", "none"])
def test_row7_without_the_lg_agent_the_gate_is_rejected_or_absent(
    tmp_path: Path, agent: str
) -> None:
    flags = ["-d", "primary_backend_language=python", "-d", f"primary_chat_agent={agent}"]
    _assert_validator_failure(
        _copier(
            tmp_path / "on",
            *flags,
            "-d",
            "frontend_backend_topology=split_service",
            "-d",
            "include_approval_gate=true",
        )
    )
    # Gate off: the removal task's `rm -f` of paths that do not exist exits 0.
    root = _render(tmp_path / "off", *flags)
    assert _has_none(root)
