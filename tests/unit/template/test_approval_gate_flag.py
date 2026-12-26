"""The include_approval_gate capability is declared as the A4 plan says (step 1)."""

from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]
COPIER = yaml.safe_load((ROOT / "copier.yaml").read_text())

GATE_FILES = (
    "/approvals.py",
    "/nodes/approval.py",
    "/tests/unit/agents/test_approval_gate.py",
    "/tests/unit/agents/test_approval_routes.py",
    "/tests/unit/agents/test_checkpointer.py",
)


def test_flag_is_off_by_default_and_not_asked():
    q = COPIER["include_approval_gate"]
    assert q["type"] == "bool" and q["default"] is False and q["when"] is False


def _task() -> str:
    tasks = [t for t in COPIER["_tasks"] if isinstance(t, str) and "include_approval_gate" in t]
    assert len(tasks) == 1
    return tasks[0]


def test_removal_task_names_the_five_paths_and_one_rm_f():
    t = _task()
    for path in GATE_FILES:
        assert path in t, path
    assert t.count("rm -f") == 1
    assert "rm -rf" not in t


def test_removal_task_precedes_the_ai_source_root_copy():
    tasks = [t for t in COPIER["_tasks"] if isinstance(t, str)]
    removal = next(i for i, t in enumerate(tasks) if "include_approval_gate" in t)
    copy = next(i for i, t in enumerate(tasks) if "cp -R" in t and "ai_source_root ~ '/. '" in t)
    assert removal < copy


def test_exclude_has_no_gate_entry():
    assert not [e for e in COPIER["_exclude"] if "approval" in str(e)]


def test_validator_names_all_three_requirements():
    v = COPIER["include_approval_gate"]["validator"]
    for needle in ("primary_chat_agent", "agent_topology", "split_service"):
        assert needle in v


def test_validator_is_declared_after_the_answer_it_reads():
    keys = list(COPIER)
    assert keys.index("include_approval_gate") > keys.index("frontend_backend_topology")
    assert keys.index("include_approval_gate") > keys.index("agent_topology")


def test_sqlite_dependency_and_floor_only_inside_the_flag_block():
    text = (ROOT / "template/_scaffold/pyproject.toml.jinja").read_text()
    start = text.index("{%- if include_approval_gate %}")
    end = text.index("{%- endif %}", start)
    block = text[start:end]
    assert (
        text.count("langgraph-checkpoint-sqlite") == block.count("langgraph-checkpoint-sqlite") == 1
    )
    assert "langgraph>=1.2,<2" in block and text.count("langgraph>=1.2,<2") == 2
