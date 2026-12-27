"""The spend cap ships with every chat app and only with one (#78, step 3).

``has_chat_app`` is derived (never asked), so the cap cannot be opted out of by an answer
nobody gave. These tests read ``copier.yaml`` as text; the renders that prove the tasks do
what they say are in ``tools/template/tests/test_spend_cap_render.py``.
"""

from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]
COPIER = yaml.safe_load((ROOT / "copier.yaml").read_text())
SPEND_PATHS = ("/spend ", "/tests/unit/spend")


def _tasks() -> list[str]:
    return [t for t in COPIER["_tasks"] if isinstance(t, str)]


def _spend_tasks(tasks: list[str]) -> list[str]:
    return [t for t in tasks if "tests/unit/spend" in t]


def test_has_chat_app_is_derived_from_chat_agent_or_rag() -> None:
    q = COPIER["has_chat_app"]
    assert q["type"] == "bool" and q["when"] is False
    assert "primary_chat_agent != 'none'" in q["default"]
    assert "include_rag_agent" in q["default"]


def test_has_chat_app_is_declared_after_the_answers_it_reads() -> None:
    keys = list(COPIER)
    assert keys.index("has_chat_app") > keys.index("include_rag_agent")
    assert keys.index("has_chat_app") > keys.index("primary_chat_agent")


def test_one_removal_task_names_both_spend_paths_and_one_rm_rf() -> None:
    (task,) = _spend_tasks(_tasks())
    for path in SPEND_PATHS:
        assert path in task, path
    assert task.count("rm -rf") == 1
    assert "has_chat_app" in task


def test_the_spend_task_does_not_ride_on_core_etl() -> None:
    (task,) = _spend_tasks(_tasks())
    assert "include_core_etl" not in task


def test_removal_precedes_the_ai_source_root_copy() -> None:
    tasks = _tasks()
    removal = next(i for i, t in enumerate(tasks) if "tests/unit/spend" in t)
    copy = next(i for i, t in enumerate(tasks) if "cp -R" in t and "ai_source_root ~ '/. '" in t)
    assert removal < copy


def test_exclude_has_no_spend_entry() -> None:
    assert not [e for e in COPIER["_exclude"] if "spend" in str(e)]


def test_break_it_a_task_after_the_copy_is_caught() -> None:
    """The ordering check is not vacuous: move the removal past the copy and it fails."""
    tasks = _tasks()
    spend = next(t for t in tasks if "tests/unit/spend" in t)
    reordered = [t for t in tasks if t is not spend] + [spend]
    removal = reordered.index(spend)
    copy = next(
        i for i, t in enumerate(reordered) if "cp -R" in t and "ai_source_root ~ '/. '" in t
    )
    assert not removal < copy


def _keys_on_chat_app(task: str) -> bool:
    return "has_chat_app" in task


def test_break_it_an_unconditional_removal_is_caught() -> None:
    """A task that dropped the has_chat_app condition fails the same check the real one passes."""
    (task,) = _spend_tasks(_tasks())
    assert _keys_on_chat_app(task)
    assert not _keys_on_chat_app(task.replace("has_chat_app", "true"))
