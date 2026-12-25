"""The include_job_queue capability is declared as the plan says (E1a, step 1, E11)."""

from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]
COPIER = yaml.safe_load((ROOT / "copier.yaml").read_text())


def test_flag_is_off_by_default_and_not_asked():
    q = COPIER["include_job_queue"]
    assert q["type"] == "bool" and q["default"] is False and q["when"] is False


def _task():
    tasks = [t for t in COPIER["_tasks"] if isinstance(t, str) and "include_job_queue" in t]
    assert len(tasks) == 1
    return tasks[0]


def test_removal_task_targets_the_jobs_package_and_its_tests_only():
    t = _task()
    assert "/' ~ ai_source_root ~ '/jobs " in t
    assert "/tests/unit/jobs'" in t
    assert t.count("rm -rf") == 1


def test_removal_task_precedes_the_ai_source_root_copy():
    tasks = [t for t in COPIER["_tasks"] if isinstance(t, str)]
    removal = next(i for i, t in enumerate(tasks) if "include_job_queue" in t)
    copy = next(i for i, t in enumerate(tasks) if "cp -R" in t and "ai_source_root ~ '/. '" in t)
    assert removal < copy


def test_exclude_has_no_jobs_entry():
    assert not [e for e in COPIER["_exclude"] if "jobs" in str(e)]


def test_boto3_only_inside_the_flag_block():
    text = (ROOT / "template/_scaffold/pyproject.toml.jinja").read_text()
    start = text.index("{%- if include_job_queue %}")
    end = text.index("{%- endif %}", start)
    assert text.count("boto3") == text[start:end].count("boto3") == 1


def test_jobs_tests_are_on_testpaths():
    text = (ROOT / "pyproject.toml").read_text()
    assert "tests/unit/jobs" in text
    assert (ROOT / "template/_scaffold/{{ py_project_root }}/tests/unit/jobs").is_dir()


def test_render_matrix_has_a_job_queue_row():
    text = (ROOT / ".github/workflows/test-render.yml").read_text()
    assert "name: job-queue" in text and "include_job_queue=true" in text
