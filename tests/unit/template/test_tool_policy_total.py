"""Item 10 of #77: the worker tool policy covers every tool, and only real tools.

`WORKER_TOOLS` is the grant table; `run_tool` is the dispatcher. The two must agree:
every tool `run_tool` can execute is granted to some worker, and every grant has an
implementation branch. `tools.py` has no project imports, so it loads by path.
"""

from __future__ import annotations

import ast
import asyncio
import importlib.util
import sys
from pathlib import Path

import pytest

SRC = (
    Path(__file__).resolve().parents[3]
    / "template/_scaffold/{{ py_project_root }}/{{ ai_source_root }}"
    / "agents/{{ lg_agent_dir }}/supervisor/tools.py"
)


def _load(path: Path = SRC, name: str = "_scaffold_supervisor_tools"):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def implemented_tools(source: str) -> set[str]:
    """String constants `run_tool` compares `name` against. Fails on a form it cannot read."""
    fn = next(
        n
        for n in ast.walk(ast.parse(source))
        if isinstance(n, ast.AsyncFunctionDef) and n.name == "run_tool"
    )
    found: set[str] = set()
    for node in ast.walk(fn):
        if not isinstance(node, ast.Compare):
            continue
        sides = [node.left, *node.comparators]
        if not any(isinstance(s, ast.Name) and s.id == "name" for s in sides):
            continue
        if any("WORKER_TOOLS" in ast.unparse(s) for s in sides):
            continue  # the grant check itself, not an implementation branch
        for s in sides:
            if isinstance(s, ast.Name):
                continue
            if isinstance(s, ast.Constant) and isinstance(s.value, str):
                found.add(s.value)
            elif isinstance(s, (ast.Set, ast.Tuple, ast.List)) and all(
                isinstance(e, ast.Constant) and isinstance(e.value, str) for e in s.elts
            ):
                found.update(e.value for e in s.elts)
            else:
                pytest.fail(f"cannot read this comparison of `name`: {ast.unparse(node)}")
    return found


@pytest.fixture
def tools():
    return _load()


def test_every_implemented_tool_is_granted(tools):
    granted = set().union(*tools.WORKER_TOOLS.values())
    missing = implemented_tools(SRC.read_text()) - granted
    assert missing == set(), f"run_tool executes tools no worker is granted: {missing}"


def test_every_grant_has_an_implementation(tools):
    granted = set().union(*tools.WORKER_TOOLS.values())
    missing = granted - implemented_tools(SRC.read_text())
    assert missing == set(), f"granted tools with no branch in run_tool: {missing}"


def _call(tools, worker, name, args=None):
    return asyncio.run(
        tools.run_tool(worker, name, args or {}, {"configurable": {"tenant_id": "t"}})
    )


@pytest.mark.parametrize(
    ("worker", "name"),
    [
        ("lookup", "delete_everything"),  # unknown tool
        ("ghost", "count_chars"),  # unknown worker
        ("lookup", "count_chars"),  # known tool, wrong worker
        ("compose", "search_knowledge"),  # known tool, wrong worker
    ],
)
def test_outside_grant_is_refused(tools, worker, name):
    with pytest.raises(tools.ToolRefused) as err:
        _call(tools, worker, name, {"text": "x", "query": "q"})
    assert err.value.reason.startswith("tool_outside_grant:")


def test_granted_tool_without_a_branch_fails_loudly(tools, monkeypatch):
    monkeypatch.setitem(tools.WORKER_TOOLS, "lookup", {"search_knowledge", "phantom"})
    with pytest.raises(tools.ToolRefused) as err:
        _call(tools, "lookup", "phantom", {"query": "q"})
    assert err.value.reason == "tool_no_implementation:phantom"


def test_policy_check_catches_an_ungranted_branch(tmp_path):
    src = SRC.read_text().replace(
        '    if name == "count_chars":',
        '    if name == "delete_everything":\n        return 0\n    if name == "count_chars":',
    )
    assert "delete_everything" in implemented_tools(src)  # the check would then flag it


def test_unreadable_comparison_fails_the_check():
    src = SRC.read_text().replace('if name == "count_chars":', "if name == other_name():")
    with pytest.raises(pytest.fail.Exception):
        implemented_tools(src)
