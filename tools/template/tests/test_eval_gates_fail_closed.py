"""Eval gates that measured nothing fail; they never report success (contract 6).

Covers the scaffold eval runner's `--gate` (an unmeasured target is NOT RUN and a
failure) and the mcp-builder evaluation script (a malformed or empty eval file is an
error exit, not zero tasks and success). The baseline gate and `--render-test` have
their own tests (`tests/unit/ml/test_baselines.py`, `test_render_skip_fails.py`).
"""

from __future__ import annotations

import asyncio
import importlib.util
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock

import jinja2
import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
RUN_TEMPLATE = (
    REPO_ROOT / "template/_scaffold/{{ py_project_root }}/{{ eval_root }}/pipelines/run.py.jinja"
)
MCP_EVAL = REPO_ROOT / ".claude/skills/mcp-builder/scripts/evaluation.py"


@pytest.fixture
def run_module(monkeypatch: pytest.MonkeyPatch) -> types.ModuleType:
    source = (
        jinja2.Environment(undefined=jinja2.StrictUndefined)
        .from_string(RUN_TEMPLATE.read_text())
        .render(
            include_ragas_grader=False,
            primary_chat_agent="rag_agent",
            lg_agent_dir="lg_agent",
            include_rag_agent=True,
        )
    )
    for name in (
        "core",
        "core.pipelines",
        "core.pipelines.corpus",
        "core.pipelines.corpus.models",
        "evals",
        "evals.graders",
        "evals.graders.citation",
        "evals.graders.custom",
        "evals.metrics",
        "evals.metrics.retrieval",
    ):
        monkeypatch.setitem(sys.modules, name, MagicMock())
    module = types.ModuleType("scaffold_eval_run")
    module.__file__ = str(RUN_TEMPLATE.parent / "run.py")
    monkeypatch.setitem(sys.modules, module.__name__, module)
    exec(compile(source, "run.py", "exec"), module.__dict__)
    return module


def _report(module: types.ModuleType, **overrides):
    fields = {
        "backend": "rag_agent",
        "generated_at": "t",
        "total_queries": 1,
        "hit_rate": 1.0,
        "mean_reciprocal_rank": 1.0,
        "mean_answer_overlap": None,
        "rows": [],
    }
    return module.HeuristicReport(**{**fields, **overrides})


def test_unmeasured_gate_target_is_not_run_and_a_failure(run_module, capsys) -> None:
    failures = run_module._check_targets(
        _report(run_module), {"mean_answer_overlap": 0.5, "hit_rate": 0.5}
    )
    out = capsys.readouterr().out
    assert "mean_answer_overlap: NOT RUN" in out
    assert "n/a" not in out and "skipped" not in out
    assert len(failures) == 1 and "mean_answer_overlap not measured" in failures[0]


def test_gate_exits_non_zero_when_a_target_was_not_measured(run_module, monkeypatch) -> None:
    monkeypatch.setattr(run_module, "BACKENDS", ["rag_agent"])
    monkeypatch.setattr(run_module, "_load_targets", lambda: {"mean_answer_overlap": 0.5})
    monkeypatch.setattr(
        run_module,
        "run_heuristic",
        lambda backend: (
            _report(run_module),
            run_module._check_targets(_report(run_module), {"mean_answer_overlap": 0.5}),
        ),
    )
    with pytest.raises(SystemExit) as exc:
        run_module.run_all_heuristic(gate=True)
    assert exc.value.code == 1


def _mcp_eval_module(monkeypatch: pytest.MonkeyPatch) -> types.ModuleType:
    monkeypatch.setitem(sys.modules, "anthropic", MagicMock())
    monkeypatch.setitem(sys.modules, "connections", MagicMock())
    spec = importlib.util.spec_from_file_location("mcp_builder_evaluation", MCP_EVAL)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    "content", ["<evaluation><qa_pair><question>q", "<evaluation></evaluation>"]
)
def test_mcp_evaluation_with_no_loadable_tasks_exits_non_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys, content: str
) -> None:
    module = _mcp_eval_module(monkeypatch)
    eval_file = tmp_path / "eval.xml"
    eval_file.write_text(content)

    connection = MagicMock()

    async def list_tools():
        return []

    connection.list_tools = list_tools
    with pytest.raises(SystemExit) as exc:
        asyncio.run(module.run_evaluation(eval_file, connection))
    assert exc.value.code not in (0, None)
    if "<qa_pair>" in content:
        assert "ParseError" in capsys.readouterr().err
