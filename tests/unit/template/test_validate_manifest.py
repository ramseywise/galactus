"""Tests for tools/template/validate_manifest.py, each run as a subprocess. V1 to V6 are from
.claude/docs/plans/2026-12-27-scaffold-slice-b-manifest-command.md, step 2."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from .test_manifest_schema import BAD_CASES, FIXTURE, ROOT

TOOL = ROOT / "tools" / "template" / "validate_manifest.py"


def run(design: Path, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(TOOL), str(design)],
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=60,
    )


def write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "design.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def with_seams(tmp_path: Path, seams: list) -> Path:
    design = yaml.safe_load(FIXTURE.read_text(encoding="utf-8"))
    adapt = next(c for c in design["components"] if c["class"] == "adapt")
    adapt["seams"] = seams
    return write(tmp_path, yaml.safe_dump(design))


def test_v1_fixture_is_clean_from_another_directory(tmp_path: Path) -> None:
    result = run(FIXTURE, tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "seam checked by text only" in result.stdout


def test_v2_missing_symbol_seam(tmp_path: Path) -> None:
    result = run(with_seams(tmp_path, ["NoSuchSettings"]), tmp_path)
    assert result.returncode == 2, result.stdout + result.stderr
    assert "seam-absent" in result.stdout
    assert "'NoSuchSettings'" in result.stdout


def test_two_components_on_one_seam_are_refused(tmp_path: Path) -> None:
    design = yaml.safe_load(FIXTURE.read_text(encoding="utf-8"))
    design["components"].append(
        {
            "id": "other-settings",
            "role": "r",
            "class": "adapt",
            "capability": "settings",
            "paths": ["src/other.py"],
            "seams": ["Settings"],
        }
    )
    result = run(write(tmp_path, yaml.safe_dump(design)), tmp_path)
    assert result.returncode == 2, result.stdout + result.stderr
    assert "seam-claimed-twice" in result.stdout
    assert "run-settings and other-settings" in result.stdout
    assert "'Settings'" in result.stdout


def test_indented_field_is_not_a_symbol_but_is_a_key(tmp_path: Path) -> None:
    assert run(with_seams(tmp_path, ["lg_model"]), tmp_path).returncode == 2
    assert run(with_seams(tmp_path, [{"key": "lg_model"}]), tmp_path).returncode == 0


def test_missing_config_key_seam(tmp_path: Path) -> None:
    result = run(with_seams(tmp_path, [{"key": "no_such_key"}]), tmp_path)
    assert result.returncode == 2
    assert "'no_such_key'" in result.stdout


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        pytest.param("project_name: x\n", "no `components:` key", id="V3"),
        pytest.param("components: [\n", "cannot read", id="V4"),
        pytest.param("- just\n- a list\n", "not a YAML mapping", id="not-a-mapping"),
    ],
)
def test_unusable_file(tmp_path: Path, text: str, expected: str) -> None:
    result = run(write(tmp_path, text), tmp_path)
    assert result.returncode == 2
    assert expected in result.stderr


def test_v5_missing_file(tmp_path: Path) -> None:
    result = run(tmp_path / "nope.yaml", tmp_path)
    assert result.returncode == 2
    assert "cannot read" in result.stderr


def test_v6_empty_components(tmp_path: Path) -> None:
    result = run(write(tmp_path, "components: []\n"), tmp_path)
    assert result.returncode == 2
    assert "components must not be empty" in result.stdout


@pytest.mark.parametrize("case", list(BAD_CASES))
def test_every_schema_rejection_exits_2(tmp_path: Path, case: str) -> None:
    components, code, _texts = BAD_CASES[case]
    result = run(write(tmp_path, yaml.safe_dump({"components": components})), tmp_path)
    assert result.returncode == 2
    assert code in result.stdout
