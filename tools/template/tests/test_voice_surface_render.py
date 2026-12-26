"""agent_surface renders: default has no voice package, voice adds it and runs its tests,
and voice with the supervisor, the approval gate or a non-LangGraph agent fails the render.

Slow: each case is one real copier render (about 4 s). `--vcs-ref HEAD` on a local template
copies the work tree, so uncommitted and untracked changes are rendered too. The
RENDER_MATRIX membership test is not slow.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO_ROOT / "tools" / "template"))

from validate_paths import RENDER_MATRIX  # noqa: E402

PKG = "backend/src/agents/assistant/voice"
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
_BANNED = re.compile(r"transcrib|speech_to_text|whisper|text_to_speech|audio_stream", re.I)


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


def test_render_matrix_includes_the_voice_profile() -> None:
    assert any("agent_surface=voice" in flag for combo in RENDER_MATRIX for flag in combo["flags"])


@pytest.mark.slow
def test_default_render_has_no_voice_files(tmp_path: Path) -> None:
    root = _render(tmp_path / "default", *_PY_LG)
    assert not (root / PKG).exists()
    assert not (root / "tests/unit/agents/test_voice.py").exists()
    assert not [p for p in root.rglob("*") if p.name.startswith("voice")]


@pytest.mark.slow
def test_voice_render_has_the_package_and_runs_its_tests(tmp_path: Path) -> None:
    root = _render(tmp_path / "voice", *_PY_LG, "-d", "agent_surface=voice")
    for name in ("__init__", "envelope", "refusals", "guard", "confirm", "graph", "state", "audio"):
        assert (root / PKG / f"{name}.py").is_file()
    assert (root / "tests/unit/agents/test_voice.py").is_file()
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "tests/unit/agents/test_voice.py",
            "-q",
            "-p",
            "no:cacheprovider",
        ],
        cwd=root,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout[-1500:]


@pytest.mark.slow
def test_voice_render_says_text_turn_and_carries_no_audio_words(tmp_path: Path) -> None:
    root = _render(tmp_path / "voice", *_PY_LG, "-d", "agent_surface=voice")
    readme = (root / "backend/src/agents/README.md").read_text()
    assert "text-turn" in readme and "no audio" in readme
    for path in (root / PKG).glob("*.py"):
        if path.name == "audio.py":  # the speech seams (A8c) legitimately name transcribe
            continue
        assert not _BANNED.search(path.read_text()), path.name
    assert not _BANNED.search(readme)


def _assert_fails(result: subprocess.CompletedProcess[str]) -> None:
    assert result.returncode != 0
    assert "agent_surface" in result.stderr + result.stdout


@pytest.mark.slow
def test_voice_with_supervisor_fails_the_render(tmp_path: Path) -> None:
    _assert_fails(
        _copier(
            tmp_path / "x", *_PY_LG, "-d", "agent_surface=voice", "-d", "agent_topology=supervisor"
        )
    )


@pytest.mark.slow
def test_voice_with_the_approval_gate_fails_the_render(tmp_path: Path) -> None:
    _assert_fails(
        _copier(
            tmp_path / "x",
            *_PY_LG,
            "-d",
            "frontend_backend_topology=split_service",
            "-d",
            "include_approval_gate=true",
            "-d",
            "agent_surface=voice",
        )
    )


@pytest.mark.slow
def test_voice_with_adk_fails_the_render(tmp_path: Path) -> None:
    _assert_fails(
        _copier(
            tmp_path / "x",
            "-d",
            "primary_backend_language=python",
            "-d",
            "primary_chat_agent=adk_agent",
            "-d",
            "agent_surface=voice",
        )
    )
