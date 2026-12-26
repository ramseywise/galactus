"""Tool boundary renders (A6): present in every render, gate-only files only with the gate.

Slow: each case is one real copier render; the agent-test cases run the render's own tests.
"""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
FIXTURE = Path(__file__).parent / "fixtures" / "graph_default.sha256"
AGENT = "backend/src/agents/assistant"
GATE_ONLY = (
    f"{AGENT}/tool_gate.py",
    f"{AGENT}/nodes/tool_approval.py",
    "tests/unit/agents/test_tool_gate.py",
)
BOTH = (f"{AGENT}/model/tool_boundary.py", "tests/unit/agents/test_tool_boundary.py")
SETTINGS = ("tool_allowlist", "tool_read_allowlist", "tool_tenant_args", "tool_timeout_seconds")

_BASE = [
    "-d", "project_name=TestProject",
    "-d", "scaffold_full_project=true",
    "-d", "include_agent_reference_library=false",
    "-d", "global_skills_source=none",
    "-d", "enable_macos_notifications=false",
    "-d", "primary_backend_language=python",
    "-d", "primary_chat_agent=lg_agent",
]  # fmt: skip
_MCP = ["-d", "include_mcp_server=true"]
_GATE = [
    "-d", "agent_topology=single",
    "-d", "frontend_backend_topology=split_service",
    "-d", "include_approval_gate=true",
]  # fmt: skip


def _render(dst: Path, *data: str) -> Path:
    argv = [
        sys.executable, "-m", "copier", "copy", "--vcs-ref", "HEAD", "--trust", "--defaults",
        "--overwrite", *_BASE, *data, str(REPO_ROOT), str(dst),
    ]  # fmt: skip
    result = subprocess.run(argv, capture_output=True, text=True, cwd=REPO_ROOT)
    assert result.returncode == 0, (result.stderr or result.stdout)[-800:]
    return dst


def _agent_tests(root: Path) -> None:
    env = {k: v for k, v in os.environ.items() if k not in ("VIRTUAL_ENV", "UV_NO_SYNC")}
    result = subprocess.run(
        ["uv", "run", "pytest", "tests/unit/agents", "-q", "-p", "no:cacheprovider"],
        cwd=root, capture_output=True, text=True, env=env,
    )  # fmt: skip
    assert result.returncode == 0, (result.stdout + result.stderr)[-2500:]


def _common(root: Path) -> None:
    for rel in BOTH:
        assert (root / rel).is_file(), rel
    settings = (root / f"{AGENT}/settings.py").read_text()
    for name in SETTINGS:
        assert name in settings


@pytest.mark.slow
def test_default_render_has_the_boundary_and_no_gate_files(tmp_path: Path) -> None:
    root = _render(tmp_path / "d")
    _common(root)
    assert not any((root / rel).exists() for rel in GATE_ONLY)
    graph = root / f"{AGENT}/graph.py"
    assert hashlib.sha256(graph.read_bytes()).hexdigest() == FIXTURE.read_text().strip()
    assert "guard_tools(" in (root / f"{AGENT}/model/mcp.py").read_text()
    _agent_tests(root)


@pytest.mark.slow
def test_mcp_render_without_the_gate_drops_writes(tmp_path: Path) -> None:
    root = _render(tmp_path / "m", *_MCP)
    _common(root)
    mcp = (root / f"{AGENT}/model/mcp.py").read_text()
    assert "guard_tools(" in mcp and "write_gate=None" in mcp
    assert not any((root / rel).exists() for rel in GATE_ONLY)
    _agent_tests(root)


@pytest.mark.slow
def test_mcp_render_with_the_gate_has_the_write_path(tmp_path: Path) -> None:
    root = _render(tmp_path / "g", *_MCP, *_GATE)
    _common(root)
    assert all((root / rel).is_file() for rel in GATE_ONLY)
    assert "write_gate=ToolApprovalGate()" in (root / f"{AGENT}/model/mcp.py").read_text()
    assert "tool_approval" in (root / f"{AGENT}/graph.py").read_text()
    _agent_tests(root)
