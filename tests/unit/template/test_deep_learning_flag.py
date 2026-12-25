"""The include_deep_learning flag is declared, off by default, and wired as the plan says."""

from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]
COPIER = yaml.safe_load((ROOT / "copier.yaml").read_text())
SCAFFOLD = ROOT / "template" / "_scaffold"


def test_flag_is_a_derived_bool_gated_on_ml():
    q = COPIER["include_deep_learning"]
    assert q["type"] == "bool" and q["when"] is False
    assert "include_ml" in q["default"] and "deep_learning" in q["default"]


def test_deep_learning_is_a_choice_and_not_a_default():
    features = COPIER["optional_features"]
    assert "deep_learning" in features["choices"].values()
    assert "deep_learning" not in features["default"]


def test_torch_sits_once_inside_the_flag_block():
    lines = (SCAFFOLD / "pyproject.toml.jinja").read_text().splitlines()
    torch_lines = [i for i, line in enumerate(lines) if '"torch' in line]
    assert len(torch_lines) == 1
    at = torch_lines[0]
    opened = max(i for i, line in enumerate(lines[:at]) if "if include_deep_learning" in line)
    closed = min(i for i, line in enumerate(lines[at:], start=at) if "endif" in line)
    assert opened < at < closed


def test_removal_task_targets_ml_deep_and_its_tests_only_and_quotes_the_paths():
    tasks = [t for t in COPIER["_tasks"] if isinstance(t, str) and "include_deep_learning" in t]
    assert len(tasks) == 1
    task = tasks[0]
    assert task.count("rm -rf") == 1
    assert "/ml/deep" in task and "/tests/unit/ml/deep" in task
    assert '"' in task  # quoted destination paths


def test_removal_task_follows_the_ml_removal_and_precedes_the_copy():
    tasks = [t for t in COPIER["_tasks"] if isinstance(t, str)]
    ml = next(i for i, t in enumerate(tasks) if "include_ml else" in t and "/ml'" in t)
    deep = next(i for i, t in enumerate(tasks) if "include_deep_learning" in t)
    copy = next(i for i, t in enumerate(tasks) if "cp -R" in t and "ml_source_root" in t)
    assert ml < deep < copy


def test_template_gitignore_has_the_anchored_checkpoint_line_and_no_bare_models():
    lines = [line.strip() for line in (SCAFFOLD / ".gitignore").read_text().splitlines()]
    assert "/models/checkpoints/" in lines
    assert "models/" not in lines


def test_ci_has_a_scheduled_ml_deep_job_and_not_a_pr_matrix_row():
    workflow = yaml.safe_load((ROOT / ".github" / "workflows" / "test-render.yml").read_text())
    triggers = workflow.get("on") or workflow.get(True)
    assert "schedule" in triggers
    job = workflow["jobs"]["ml-deep"]
    assert "schedule" in job["if"] and "workflow_dispatch" in job["if"]
    assert "pull_request" not in job["if"]
    rows = workflow["jobs"]["render"]["strategy"]["matrix"]["include"]
    assert not any("deep_learning" in str(row.get("args", "")) for row in rows)
    rendered = "\n".join(str(step.get("run", "")) for step in job["steps"])
    assert "deep_learning" in rendered
