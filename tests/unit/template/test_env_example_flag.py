"""The env-example test ships with every chat app, and its twin with every TS backend (#98).

``copier.yaml`` is read as text; the renders that run the scans are in
``tools/template/tests/test_env_example_render.py``.
"""

from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]
COPIER = yaml.safe_load((ROOT / "copier.yaml").read_text())
SCAFFOLD = ROOT / "template" / "_scaffold"
TEST_NAME = "test_env_example_documented.py"


def _task() -> str:
    tasks = [t for t in COPIER["_tasks"] if isinstance(t, str) and TEST_NAME in t]
    assert len(tasks) == 1
    return tasks[0]


def _keys_on_chat_app(task: str) -> bool:
    return "has_chat_app" in task


def test_removal_task_keys_on_has_chat_app_and_removes_one_file() -> None:
    task = _task()
    assert _keys_on_chat_app(task)
    assert task.count("rm -f") == 1 and "rm -rf" not in task


def test_removal_names_the_rendered_file_not_the_jinja_source() -> None:
    """Tasks run after rendering, so the staged name has no .jinja suffix."""
    assert f"{TEST_NAME}'" in _task()
    assert f"{TEST_NAME}.jinja" not in _task()


def test_removal_precedes_the_ai_source_root_copy() -> None:
    tasks = [t for t in COPIER["_tasks"] if isinstance(t, str)]
    removal = next(i for i, t in enumerate(tasks) if TEST_NAME in t)
    copy = next(i for i, t in enumerate(tasks) if "cp -R" in t and "ai_source_root ~ '/. '" in t)
    assert removal < copy


def test_both_scans_exist_in_the_scaffold() -> None:
    py = next(SCAFFOLD.glob("*py_project_root*"))
    assert (py / "tests" / "unit" / f"{TEST_NAME}.jinja").is_file()
    ts = next(SCAFFOLD.glob("*ts_project_root*"))
    assert next(ts.rglob("__tests__/envExample.test.ts")).is_file()


def test_the_basename_is_unique_in_the_repo() -> None:
    """Two files with one basename collide in a single pytest session."""
    found = [p for p in ROOT.rglob(f"{TEST_NAME}*") if ".venv" not in p.parts]
    assert len(found) == 1, found


def test_env_example_documents_the_spend_knobs() -> None:
    text = (SCAFFOLD / ".env.example.jinja").read_text()
    for name in ("SPEND_CAP_USD", "SPEND_DB_PATH", "SPEND_RESERVATION_TTL_S"):
        assert f"# {name}=" in text


def test_break_it_a_removal_that_ignores_chat_apps_is_caught() -> None:
    assert not _keys_on_chat_app(_task().replace("has_chat_app", "true"))
