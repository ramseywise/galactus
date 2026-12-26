"""The include_long_term_memory capability is declared as the A5 plan says (step 1)."""

from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]
COPIER = yaml.safe_load((ROOT / "copier.yaml").read_text())

MEMORY_FILES = (
    "/memory.py",
    "/nodes/memory.py",
    "/tests/unit/agents/test_memory.py",
)


def test_flag_is_off_by_default_and_asked_only_for_the_valid_shape():
    q = COPIER["include_long_term_memory"]
    assert q["type"] == "bool" and q["default"] is False
    for needle in ("lg_agent", "single", "split_service"):
        assert needle in q["when"]


def test_long_term_agent_memory_alone_leaves_flag_off():
    # FA-509: the flag is asked, never derived from the agent_memory answer.
    q = COPIER["include_long_term_memory"]
    assert "agent_memory" not in str(q["default"])
    assert "agent_memory" not in q["when"]


def _task() -> str:
    tasks = [t for t in COPIER["_tasks"] if isinstance(t, str) and "include_long_term_memory" in t]
    assert len(tasks) == 1
    return tasks[0]


def test_removal_task_names_the_three_paths_and_one_rm_f():
    t = _task()
    for path in MEMORY_FILES:
        assert path in t, path
    assert t.count("rm -f") == 1
    assert "rm -rf" not in t
    assert t.count(".py") == 3


def test_removal_task_precedes_the_ai_source_root_copy():
    tasks = [t for t in COPIER["_tasks"] if isinstance(t, str)]
    removal = next(i for i, t in enumerate(tasks) if "include_long_term_memory" in t)
    copy = next(i for i, t in enumerate(tasks) if "cp -R" in t and "ai_source_root ~ '/. '" in t)
    assert removal < copy


def test_validator_names_all_three_requirements_and_the_flag():
    v = COPIER["include_long_term_memory"]["validator"]
    for needle in (
        "include_long_term_memory",
        "primary_chat_agent",
        "agent_topology",
        "split_service",
    ):
        assert needle in v


def test_validator_is_declared_after_the_answers_it_reads():
    keys = list(COPIER)
    assert keys.index("include_long_term_memory") > keys.index("frontend_backend_topology")
    assert keys.index("include_long_term_memory") > keys.index("agent_topology")


def test_agent_memory_help_no_longer_claims_durable_memory():
    help_text = COPIER["agent_memory"]["help"]
    assert "durable cross-session" not in help_text
    assert "include_long_term_memory" in help_text


def test_langgraph_floor_is_raised_only_for_the_flag():
    text = (ROOT / "template/_scaffold/pyproject.toml.jinja").read_text()
    assert "{%- elif include_long_term_memory %}" in text
    assert text.count('"langgraph>=1.2,<2"') == 2
    assert text.count('"langgraph>=0.2.60"') == 1


def test_state_pin_fixture_exists():
    fixture = ROOT / "tools/template/tests/fixtures/state_default.sha256"
    assert len(fixture.read_text().strip()) == 64
