"""preview_defaults: the tool prints Copier's own resolution, proven for asked questions.

`test_preview_matches_real_render` renders the template for real (about 3 s each), so it
needs the `copier` binary and a git checkout. Derived (`when: false`) values are not
compared with a render by anything here.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import copier_defaults
import preview_defaults
import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]

OVERRIDE_SETS = [
    pytest.param({}, id="defaults"),
    pytest.param({"project_type": "ml_model"}, id="ml_model"),
    pytest.param({"external_systems": ["slack", "github"]}, id="external_systems"),
]


def _real_answers(overrides: dict[str, object], dst: Path) -> dict[str, object]:
    flags: list[str] = []
    for key, value in overrides.items():
        flags += ["-d", f"{key}={preview_defaults.inline(value)}"]
    # The invocation render_diff.render_profile uses.
    cmd = ["copier", "copy", "--vcs-ref", "HEAD", "--defaults", "--trust", *flags, ".", str(dst)]
    result = subprocess.run(cmd, cwd=REPO_ROOT, capture_output=True, text=True)
    assert result.returncode == 0, (result.stderr or result.stdout)[-600:]
    answers = yaml.safe_load((dst / ".copier-answers.yml").read_text())
    return {k: v for k, v in answers.items() if k not in {"_commit", "_src_path"}}


@pytest.mark.parametrize("overrides", OVERRIDE_SETS)
def test_preview_matches_real_render(overrides: dict[str, object], tmp_path: Path) -> None:
    hint = (
        "The render reads copier.yaml at HEAD and the tool reads the working tree: check "
        "`git diff --stat HEAD -- copier.yaml` first. Otherwise the tool is wrong; fix the "
        "tool, never the expected values."
    )
    real = _real_answers(overrides, tmp_path / "dst")

    values, hidden = preview_defaults.preview(overrides)
    asked = {name: value for name, value in values.items() if name not in hidden}

    assert set(asked) == set(real), hint
    assert asked == real, hint


def test_invalid_choice_is_rejected(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        preview_defaults.main(["project_type=ml"])

    assert exc.value.code == 2
    assert "project_type" in capsys.readouterr().err


def test_unknown_override_is_rejected(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        preview_defaults.main(["no_such_question=1"])

    assert exc.value.code == 2
    captured = capsys.readouterr()
    assert "no_such_question" in captured.err
    assert captured.out == ""


def test_block_scalar_default_resolves(capsys: pytest.CaptureFixture[str]) -> None:
    assert preview_defaults.main(["--all"]) == 0

    out = capsys.readouterr().out
    lines = [line for line in out.splitlines() if ": " in line]
    assert lines
    assert not [line for line in lines if line.split(": ", 1)[1].strip() in {">-", ">", "|"}]
    assert "(unresolved:" not in out
    assert "{{" not in out


def test_all_prints_every_question(capsys: pytest.CaptureFixture[str]) -> None:
    values, hidden = copier_defaults.resolve_all({})
    assert preview_defaults.main(["--all"]) == 0

    out = capsys.readouterr().out
    before, heading, after = out.partition(preview_defaults.DERIVED_HEADING)
    assert heading
    names_before = {line.split(":", 1)[0] for line in before.splitlines() if ":" in line}
    names_after = {line.split(":", 1)[0] for line in after.splitlines() if ":" in line}
    assert names_before == set(values) - hidden
    assert names_after == set(hidden)


def test_without_all_only_asked_questions_are_printed(capsys: pytest.CaptureFixture[str]) -> None:
    assert preview_defaults.main(["project_type=rag"]) == 0

    out = capsys.readouterr().out
    assert "project_type: rag" in out.splitlines()
    assert preview_defaults.DERIVED_HEADING not in out
    assert "py_project_root:" not in out
