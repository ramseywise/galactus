"""Audio seams (A8c) render only with agent_surface=voice, and their rendered tests pass.

Slow: each case is one real copier render. The module is non-duplex: transcribe and speak
once per turn, fakes in the tests tree, no provider.
"""

from __future__ import annotations

import ast
import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO_ROOT / "tools" / "template"))

from validate_paths import RENDER_MATRIX  # noqa: E402

AUDIO = "backend/src/agents/assistant/voice/audio.py"
TEST = "tests/unit/agents/test_audio.py"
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
    "-d",
    "primary_backend_language=python",
    "-d",
    "primary_chat_agent=lg_agent",
]


def _render(dst: Path, *data: str) -> Path:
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
    result = subprocess.run(argv, capture_output=True, text=True, cwd=REPO_ROOT)
    assert result.returncode == 0, (result.stderr or result.stdout)[-800:]
    return dst


def test_render_matrix_expects_the_audio_files() -> None:
    voice = [c for c in RENDER_MATRIX if "agent_surface=voice" in c["flags"]]
    assert voice and all(AUDIO in c["expect_paths"] and TEST in c["expect_paths"] for c in voice)


@pytest.mark.slow
def test_voice_render_has_audio_and_chat_render_lacks_it(tmp_path: Path) -> None:
    voice = _render(tmp_path / "voice", "-d", "agent_surface=voice")
    assert (voice / AUDIO).is_file() and (voice / TEST).is_file()
    chat = _render(tmp_path / "chat")
    assert not (chat / AUDIO).exists() and not (chat / TEST).exists()


@pytest.mark.slow
def test_rendered_audio_tests_pass(tmp_path: Path) -> None:
    root = _render(tmp_path / "voice", "-d", "agent_surface=voice")
    result = subprocess.run(
        [sys.executable, "-m", "pytest", TEST, "-q", "-p", "no:cacheprovider"],
        cwd=root,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout[-1500:]
    assert "skipped" not in result.stdout


@pytest.mark.slow
def test_no_fake_symbol_in_shipped_module(tmp_path: Path) -> None:
    root = _render(tmp_path / "voice", "-d", "agent_surface=voice")
    tree = ast.parse((root / AUDIO).read_text())
    names = [n.name for n in ast.walk(tree) if isinstance(n, (ast.ClassDef, ast.FunctionDef))]
    assert not [n for n in names if n.startswith("Fake")]


@pytest.mark.slow
def test_no_live_provider_import_in_shipped_module(tmp_path: Path) -> None:
    root = _render(tmp_path / "voice", "-d", "agent_surface=voice")
    tree = ast.parse((root / AUDIO).read_text())
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    assert imported <= {"__future__", "math", "os", "collections", "dataclasses", "typing"}
    assert not re.search(
        r"whisper|text_to_speech|speech_to_text|audio_stream", (root / AUDIO).read_text(), re.I
    )
