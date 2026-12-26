"""check-versions.sh must compare the root `learning` dependency group, and only that group.

The script is copied into a tmp tree laid out as `<ws>/galactus/...` so its workspace-relative
consumer path resolves to a pyproject we control.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]

_VERSIONS = """\
[py]
requires-python = ">=3.12"
google-adk = "==2.17.1"
langgraph = "==1.3.5"

[[consumers]]
name = "galactus"
manifest = "galactus/pyproject.toml"
kind = "pyproject"
"""


def _run(tmp_path: Path, pyproject: str) -> subprocess.CompletedProcess[str]:
    root = tmp_path / "ws" / "galactus"
    script_dir = root / "tools" / "template"
    script_dir.mkdir(parents=True)
    shutil.copy(REPO / "tools" / "template" / "check-versions.sh", script_dir)
    (root / "versions.toml").write_text(_VERSIONS)
    (root / "pyproject.toml").write_text(pyproject)
    return subprocess.run(
        ["bash", str(script_dir / "check-versions.sh")], capture_output=True, text=True, check=False
    )


def _pyproject(adk: str, dev_langgraph: str = ">=1.3.5,<2") -> str:
    return f"""\
[project]
name = "x"
dependencies = []

[dependency-groups]
dev = ["langgraph{dev_langgraph}"]
learning = ["google-adk[mcp]{adk}", "langgraph==1.3.5"]
"""


def test_matching_learning_group_is_clean(tmp_path):
    result = _run(tmp_path, _pyproject("==2.17.1"))
    assert result.returncode == 0, result.stdout + result.stderr
    assert "2 shared dependencies aligned" in result.stdout


def test_changed_learning_pin_is_reported_by_package_name(tmp_path):
    result = _run(tmp_path, _pyproject("==2.18.0"))
    assert result.returncode == 1, result.stdout + result.stderr
    assert "google-adk" in result.stdout
    assert "==2.18.0" in result.stdout


def test_other_groups_are_not_compared(tmp_path):
    result = _run(tmp_path, _pyproject("==2.17.1", dev_langgraph=">=9"))
    assert result.returncode == 0, result.stdout + result.stderr
