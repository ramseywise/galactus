"""The CI suite filter skips only untouched runs/ suites and fails toward running all."""

from __future__ import annotations

import importlib.util
from pathlib import Path

_PATH = Path(__file__).resolve().parents[2] / "tools" / "ci" / "select_suites.py"
_spec = importlib.util.spec_from_file_location("select_suites", _PATH)
assert _spec and _spec.loader
sel = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sel)

TESTPATHS = [
    "runs/ai/marketing-comms/tests",
    "runs/ml/customer segmentation/tests",
    "runs/ml/fraud/tests",
    "runs/_shared/tests",
    "review/tests",
    "template/_scaffold/{{ py_project_root }}/tests/unit/ml",
]
RUNS = [
    "runs/ai/marketing-comms/tests",
    "runs/ml/customer segmentation/tests",
    "runs/ml/fraud/tests",
]


def test_a_change_to_one_run_skips_the_other_runs_only() -> None:
    ignores, render = sel.select(["runs/ml/fraud/src/run.py"], TESTPATHS)
    assert ignores == ["runs/ai/marketing-comms/tests", "runs/ml/customer segmentation/tests"]
    assert render is False


def test_non_run_suites_are_never_skipped() -> None:
    ignores, _ = sel.select(["README.md"], TESTPATHS)
    assert ignores == RUNS
    assert "review/tests" not in ignores and "runs/_shared/tests" not in ignores


def test_a_scaffold_change_runs_every_run_and_the_renders() -> None:
    changed = ["template/_scaffold/{{ py_project_root }}/ml/stats.py"]
    assert sel.select(changed, TESTPATHS) == ([], True)


def test_shared_dependencies_run_everything() -> None:
    for c in ["uv.lock", "pyproject.toml", "runs/_shared/x.py", ".github/workflows/ci.yml"]:
        ignores, _ = sel.select([c], TESTPATHS)
        assert ignores == [], c


def test_an_empty_change_list_runs_everything() -> None:
    assert sel.select([], TESTPATHS) == ([], True)
    assert sel.select(["", "  "], TESTPATHS) == ([], True)


def test_renders_run_for_template_canon_and_render_tests() -> None:
    for c in [".claude/specs/agent-safety.md", "template/copier.yaml", "tools/template/x.py"]:
        assert sel.select([c], TESTPATHS)[1] is True, c
    assert sel.select(["review/cli.py"], TESTPATHS)[1] is False


def test_a_prefix_lookalike_run_does_not_count_as_a_change() -> None:
    ignores, _ = sel.select(["runs/ml/fraud-v2/x.py"], TESTPATHS)
    assert "runs/ml/fraud/tests" in ignores


def test_main_runs_everything_when_the_change_list_is_missing(tmp_path, capsys) -> None:
    out = tmp_path / "ignores.txt"
    assert sel.main(["x", str(tmp_path / "missing.txt"), str(out)]) == 0
    assert out.read_text() == ""
    assert "render=true" in capsys.readouterr().out


def test_every_run_testpath_in_pyproject_maps_to_its_run_folder() -> None:
    suites = sel.run_suites(sel.testpaths_from_pyproject())
    assert suites, "no runs/ testpaths found"
    for tp, run in suites.items():
        assert tp.startswith(run) and run.count("/") == 3
