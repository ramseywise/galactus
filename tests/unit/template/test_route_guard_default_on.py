"""The route guard is default-on for every chat app, not only the lg agent (#78, step 4).

The route enumeration test is removed only when the project has no chat app
(``has_chat_app``). Otherwise it stays, so a new bare route fails the rendered suite.
The renders that run it are in ``tools/template/tests/test_spend_cap_render.py``.
"""

from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]
COPIER = yaml.safe_load((ROOT / "copier.yaml").read_text())
SCAFFOLD = ROOT / "template" / "_scaffold"


def _removal() -> str:
    tasks = [t for t in COPIER["_tasks"] if isinstance(t, str) and "test_route_guards.py" in t]
    assert len(tasks) == 1
    return tasks[0]


def _keys_on_chat_app(task: str) -> bool:
    return "has_chat_app" in task


def test_route_guard_test_removal_keys_on_has_chat_app() -> None:
    task = _removal()
    assert _keys_on_chat_app(task)
    assert task.count("rm -f") == 1


def test_route_guard_test_is_not_gated_on_an_opt_in_flag() -> None:
    task = _removal()
    for opt_in in ("include_approval_gate", "include_deep_research", "include_job_queue"):
        assert opt_in not in task


def test_the_route_guard_module_and_its_tests_exist_in_the_scaffold() -> None:
    py = next(SCAFFOLD.glob("*py_project_root*"))
    assert (py / "tests" / "unit" / "routes" / "test_route_guards.py.jinja").is_file()
    assert next(py.rglob("agents/route_guard.py")).is_file()


def test_the_ts_route_guard_has_a_test() -> None:
    ts = next(SCAFFOLD.glob("*ts_project_root*"))
    assert next(ts.rglob("api/__tests__/routeGuard.test.ts")).is_file()
    assert next(ts.rglob("api/routeGuard.ts")).is_file()


def test_break_it_a_removal_that_ignores_chat_apps_is_caught() -> None:
    """Swap the key for a constant and the check the real task passes now fails."""
    assert not _keys_on_chat_app(_removal().replace("has_chat_app", "false"))
