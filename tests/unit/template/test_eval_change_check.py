"""Item 7 (guard half) of #77: golden and threshold edits must say why.

`scripts/check_eval_changes.py` is stdlib-only and run as CI does: a file of changed
paths plus `PR_BODY` in the environment. A check that cannot run fails.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
SCAFFOLD = ROOT / "template" / "_scaffold"
SCRIPT = SCAFFOLD / "scripts" / "check_eval_changes.py"
CI = SCAFFOLD / ".github" / "workflows" / "ci.yml.jinja"

GOLDEN = "data/raw_corpus/golden_qa.jsonl"
TARGETS = "evals/targets.yaml"
GRADER = "evals/graders/judges/base.py"


def _run(tmp_path: Path, paths: list[str] | None, body: str | None) -> subprocess.CompletedProcess:
    listing = tmp_path / "changed.txt"
    if paths is not None:
        listing.write_text("\n".join(paths) + ("\n" if paths else ""))
    env = {"PATH": "/usr/bin:/bin"}
    if body is not None:
        env["PR_BODY"] = body
    return subprocess.run(
        [sys.executable, str(SCRIPT), str(listing)], capture_output=True, text=True, env=env
    )


def test_golden_only_diff_fails(tmp_path):
    assert _run(tmp_path, [GOLDEN], "fix typo").returncode == 1


def test_golden_with_grader_change_fails_without_reason(tmp_path):
    result = _run(tmp_path, [GOLDEN, GRADER], "")
    assert result.returncode == 1
    assert "moved together" in result.stdout


def test_golden_with_reason_line_passes(tmp_path):
    body = "Summary\n\neval-change: added 12 refund cases, thresholds unchanged\n"
    assert _run(tmp_path, [GOLDEN, GRADER], body).returncode == 0


def test_targets_change_needs_reason(tmp_path):
    assert _run(tmp_path, [TARGETS], "").returncode == 1
    assert _run(tmp_path, [TARGETS], "eval-change: raise recall floor").returncode == 0


def test_reason_line_must_have_a_reason(tmp_path):
    assert _run(tmp_path, [GOLDEN], "eval-change:").returncode == 1
    assert _run(tmp_path, [GOLDEN], "eval-change:   \n").returncode == 1


def test_missing_pr_body_means_no_reason_not_skip(tmp_path):
    assert _run(tmp_path, [GOLDEN], None).returncode == 1


def test_scoring_change_alone_passes(tmp_path):
    assert _run(tmp_path, [GRADER, "src/app.py"], "").returncode == 0


def test_unrelated_diff_passes(tmp_path):
    assert _run(tmp_path, ["README.md", "src/app.py"], None).returncode == 0


def test_empty_list_fails(tmp_path):
    assert _run(tmp_path, [], "eval-change: x").returncode != 0


def test_missing_list_file_fails(tmp_path):
    assert _run(tmp_path, None, "eval-change: x").returncode != 0


@pytest.mark.parametrize("path", ["eval/targets.yaml.jinja", "evals/sub/targets.yaml"])
def test_targets_variants_are_caught(tmp_path, path):
    assert _run(tmp_path, [path], "").returncode == 1


def test_ci_job_is_wired_safely():
    ci = CI.read_text().replace("{% raw %}", "").replace("{% endraw %}", "")
    assert "check_eval_changes.py" in ci
    assert "fetch-depth: 0" in ci
    assert "github.event_name == 'pull_request'" in ci
    # the PR body goes through env, never interpolated into a shell line
    assert "PR_BODY: ${{ github.event.pull_request.body }}" in ci
    run_lines = [ln for ln in ci.splitlines() if ln.strip().startswith("run:")]
    assert not any("pull_request.body" in ln for ln in run_lines)


def test_no_workflow_regenerates_goldens():
    """No golden-regenerating command exists today; this fails if one is wired into CI."""
    pattern = ("regenerate", "regen-golden", "make golden", "golden-regen")
    for wf in (SCAFFOLD / ".github" / "workflows").glob("*"):
        # comments may mention the word; only executable lines count
        text = "\n".join(
            ln for ln in wf.read_text().lower().splitlines() if not ln.strip().startswith("#")
        )
        assert not any(p in text for p in pattern), f"{wf.name} invokes a golden regenerate target"
    makefile = (SCAFFOLD / "Makefile.jinja").read_text().lower()
    assert "regenerate-golden" not in makefile and "golden-regen" not in makefile
