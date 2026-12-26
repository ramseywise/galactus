"""Token streaming renders: shared streaming.py, ADK stream tests, guards on/off, principal source.

Slow: each case is one real copier render. `--vcs-ref HEAD` copies the work tree, so
uncommitted files are rendered.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
STREAMING = "backend/src/agents/streaming.py"
ADK_API = "backend/src/agents/assistant/api"
_BASE = [
    "-d", "project_name=TestProject",
    "-d", "scaffold_full_project=true",
    "-d", "include_agent_reference_library=false",
    "-d", "global_skills_source=none",
    "-d", "enable_macos_notifications=false",
    "-d", "primary_backend_language=python",
]  # fmt: skip


def _render(dst: Path, *data: str) -> Path:
    argv = [
        sys.executable, "-m", "copier", "copy", "--vcs-ref", "HEAD", "--trust",
        "--defaults", "--overwrite", *_BASE, *data, str(REPO_ROOT), str(dst),
    ]  # fmt: skip
    result = subprocess.run(argv, capture_output=True, text=True, cwd=REPO_ROOT)
    assert result.returncode == 0, (result.stderr or result.stdout)[-800:]
    return dst


def _find(root: Path, name: str) -> list[Path]:
    return [p for p in root.rglob(name) if ".git" not in p.parts]


@pytest.mark.slow
def test_lg_render_has_streaming_module_and_no_adk_stream_tests(tmp_path: Path) -> None:
    root = _render(tmp_path / "lg", "-d", "primary_chat_agent=lg_agent")
    assert (root / STREAMING).is_file()
    assert "GUARDS_RENDERED = True" in (root / STREAMING).read_text()
    assert (root / "tests/unit/streaming").is_dir()
    assert not (root / "tests/unit/adk_stream").exists()
    # the LangGraph stream route, its scripted tests and the shared fake render together
    agent = root / "backend/src/agents/assistant"
    assert "/chat/stream" in (agent / "main.py").read_text()
    assert "delta_sink" in (agent / "model/gateway.py").read_text()
    assert (root / "tests/unit/agents/test_lg_stream.py").is_file()
    assert (root / "tests/unit/agents/_fakes.py").is_file()


@pytest.mark.slow
def test_adk_unguarded_render_has_no_guardrails_import(tmp_path: Path) -> None:
    root = _render(tmp_path / "adk", "-d", "primary_chat_agent=adk_agent")
    text = (root / STREAMING).read_text()
    assert "GUARDS_RENDERED = False" in text
    assert "guardrails" not in text
    assert (root / "tests/unit/adk_stream").is_dir()
    assert not (root / "backend/src/guardrails").exists()
    assert not (root / "tests/unit/agents").exists()  # no LG stream tests in an ADK render


@pytest.mark.slow
def test_adk_guarded_render_imports_guards_lazily(tmp_path: Path) -> None:
    root = _render(
        tmp_path / "adkg",
        "-d",
        "primary_chat_agent=adk_agent",
        "-d",
        "include_security_guards=true",
    )
    text = (root / STREAMING).read_text()
    assert "GUARDS_RENDERED = True" in text
    assert "from guardrails.guards import check_output" in text
    # the import lives inside resolve_guard, never at module level
    assert not any(line.startswith("from guardrails") for line in text.splitlines())


@pytest.mark.slow
def test_principal_source_follows_topology(tmp_path: Path) -> None:
    single = _render(tmp_path / "single", "-d", "primary_chat_agent=adk_agent")
    single_text = (single / ADK_API / "principal.py").read_text()
    assert "dev:local" in single_text and "from middleware" not in single_text
    split = _render(
        tmp_path / "split",
        "-d", "primary_chat_agent=adk_agent",
        "-d", "frontend_backend_topology=split_service",
    )  # fmt: skip
    split_text = (split / ADK_API / "principal.py").read_text()
    assert "get_current_user_id" in split_text and "stream_auth_unavailable" in split_text


@pytest.mark.slow
def test_typescript_only_render_has_no_streaming_module(tmp_path: Path) -> None:
    result = subprocess.run(
        [
            sys.executable, "-m", "copier", "copy", "--vcs-ref", "HEAD", "--trust", "--defaults",
            "--overwrite", "-d", "project_name=TestProject", "-d", "scaffold_full_project=true",
            "-d", "include_agent_reference_library=false", "-d", "global_skills_source=none",
            "-d", "enable_macos_notifications=false", "-d", "primary_backend_language=typescript",
            str(REPO_ROOT), str(tmp_path / "ts"),
        ],
        capture_output=True, text=True, cwd=REPO_ROOT,
    )  # fmt: skip
    assert result.returncode == 0, (result.stderr or result.stdout)[-800:]
    assert not _find(tmp_path / "ts", "streaming.py")
