"""A layering render (project_type=existing_repo) must not delete the host repo's own paths.

Optional components that render straight to the destination (mcp/, llm/, .claude/ for the
vanilla profile, .claude/docs/companion) used to be removed after the render by `rm -rf`
tasks, which could not tell the render's files from the host's and deleted both. They are
now left out of the render through `_exclude`. These tests pre-create those paths in the
destination, render the live template into it, and check every byte survives.

Slow: each case is one real copier render of the working tree (about 5 s).
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
pytestmark = pytest.mark.slow

HOST_FILES = {
    "mcp/server.py": "print('host mcp server')\n",
    "llm/client.py": "HOST = True\n",
    ".agents/notes.md": "host agents dir\n",
    ".claude/docs/companion/notes.md": "host companion notes\n",
    ".claude/skills/code-review/SKILL.md": "host's own code-review skill\n",
}


def _seed_host(dst: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        path = dst / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


def _render(dst: Path, *data: str) -> None:
    argv = [
        sys.executable, "-m", "copier", "copy", "--vcs-ref", "HEAD", "--trust",
        "--defaults", "--overwrite",
        "-d", "project_name=Host Repo",
        "-d", "project_type=existing_repo",
        "-d", "include_mcp_server=false",
        "-d", "include_llm_kit=false",
        "-d", "include_dev_companion=false",
        "-d", "global_skills_source=none",
        "-d", "enable_macos_notifications=false",
    ]  # fmt: skip
    for item in data:
        argv += ["-d", item]
    env = {k: v for k, v in os.environ.items() if k not in ("VIRTUAL_ENV", "UV_NO_SYNC")}
    result = subprocess.run(
        [*argv, str(REPO_ROOT), str(dst)],
        capture_output=True,
        text=True,
        env=env,
        timeout=300,
    )
    assert result.returncode == 0, result.stderr[-3000:]


def _assert_survived(dst: Path, files: dict[str, str]) -> None:
    changed = {
        rel: (dst / rel).read_text() if (dst / rel).exists() else None
        for rel, text in files.items()
        if not (dst / rel).exists() or (dst / rel).read_text() != text
    }
    assert changed == {}, f"host paths deleted or rewritten by the render: {changed}"


def test_layering_render_keeps_host_mcp_llm_agents_and_companion(tmp_path: Path) -> None:
    dst = tmp_path / "host"
    _seed_host(dst, HOST_FILES)
    _render(dst)
    _assert_survived(dst, HOST_FILES)
    # The render still layered its harness in.
    assert (dst / ".claude" / "settings.json").is_file()


def test_vanilla_layering_render_leaves_host_claude_dir_alone(tmp_path: Path) -> None:
    dst = tmp_path / "host"
    files = {**HOST_FILES, ".claude/settings.json": '{"host": true}\n'}
    _seed_host(dst, files)
    _render(dst, "agent_config_profile=vanilla")
    _assert_survived(dst, files)
    # vanilla ships no harness: nothing of the template's lands under .claude/.
    assert not (dst / ".claude" / "hooks").exists()
