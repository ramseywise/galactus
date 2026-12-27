"""The include_deep_research capability is declared as the X1 plan says (step 1)."""

from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]
COPIER = yaml.safe_load((ROOT / "copier.yaml").read_text())
TASKS = [t for t in COPIER["_tasks"] if isinstance(t, str)]

REMOVED = (
    "core/research",
    "agents/deep_research",
    "tests/unit/research",
    "tests/unit/agents/test_deep_research.py",
)


def _removal_index() -> int:
    hits = [i for i, t in enumerate(TASKS) if "include_deep_research" in t]
    assert len(hits) == 1
    return hits[0]


def _core_removal_index() -> int:
    hits = [
        i
        for i, t in enumerate(TASKS)
        if "include_core_etl or (not scaffold_full_project)" in t and "rm -rf" in t
    ]
    assert len(hits) == 1
    return hits[0]


def test_flag_defaults_false_and_when_false():
    q = COPIER["include_deep_research"]
    assert q["type"] == "bool" and q["default"] is False and q["when"] is False


def test_validator_rejects_observability_none():
    v = COPIER["include_deep_research"]["validator"]
    assert "observability_provider == 'none'" in v and "observability.pricing" in v


def test_validator_rejects_ml_shape_and_non_python():
    v = COPIER["include_deep_research"]["validator"]
    assert "not has_python" in v and "is_ml_shaped" in v and "not scaffold_full_project" in v


def test_validator_requires_include_core_etl():
    v = COPIER["include_deep_research"]["validator"]
    assert "not include_core_etl" in v


def test_validator_is_declared_after_every_answer_it_reads():
    keys = list(COPIER)
    for name in (
        "observability_provider",
        "include_core_etl",
        "has_python",
        "is_ml_shaped",
        "scaffold_full_project",
    ):
        assert keys.index("include_deep_research") > keys.index(name), name


def test_removal_task_names_all_four_paths_and_precedes_core_task():
    t = TASKS[_removal_index()]
    for path in REMOVED:
        assert path in t, path
    assert t.count("rm -rf") == 1
    assert "/_scaffold/" in t  # staged paths, never the destination
    assert _removal_index() < _core_removal_index()
    copy = next(i for i, x in enumerate(TASKS) if "/core && cp -R" in x)
    assert _removal_index() < copy


def test_core_tasks_unchanged():
    core = TASKS[_core_removal_index()]
    for needle in (
        "/core ",
        "/tests/unit/core ",
        "/tests/unit/retrieval ",
        "/tests/unit/migrations",
    ):
        assert needle in core
    # include_url_fetch (#78) keeps core/outbound alone, so its branch removes core/research
    # with the other ETL packages; deep research itself must not touch the task.
    assert "deep_research" not in core
    assert "research" not in core.split("if include_url_fetch else")[1]
    copy = next(x for x in TASKS if "/core && cp -R" in x)
    assert "research" not in copy and "include_core_etl" in copy
    assert not [e for e in COPIER["_exclude"] if "research" in str(e)]


def test_web_research_rm_task_unchanged():
    t = next(x for x in TASKS if "integrations/web_research.py" in x)
    assert "include_web_research" in t and "rm -f" in t and "deep_research" not in t
