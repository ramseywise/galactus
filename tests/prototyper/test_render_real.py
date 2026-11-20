"""Real-copier renders (slow; excluded by addopts). Spec "Scaffold validity" for one agent
and one ML case. The source is the live repo root (spec premise P5)."""

from __future__ import annotations

import os
import re
import subprocess

import pytest
import yaml

from prototyper.answers import load_choices
from prototyper.gapmap import build_plan
from prototyper.render import render_scaffold
from prototyper.runfs import RunDir
from prototyper.schemas import Component
from prototyper.sections import repo_root

ROOT = repo_root()
pytestmark = pytest.mark.slow


def _answers_file(scaffold):
    found = sorted(scaffold.glob(".copier-answers*.y*ml"))
    assert found, sorted(p.name for p in scaffold.iterdir())
    return yaml.safe_load(found[0].read_text())


def _render(tmp_path, components, track, name):
    run = RunDir(tmp_path / "run")
    (tmp_path / "run").mkdir()
    choices = load_choices(ROOT)
    plan = build_plan(components, track, choices, project_name=name)
    assert plan.rejected == []
    env = {k: v for k, v in os.environ.items() if k != "PROTOTYPER_COPIER_CMD"}
    result = render_scaffold(run, plan.answers, repo_root=ROOT, env=env, choices=choices)
    assert result.exit_code == 0, result.stderr_tail
    assert result.scaffold_path is not None
    assert any(p.is_file() for p in result.scaffold_path.rglob("*"))
    return result.scaffold_path


def _scaffold_collects(scaffold):
    env = {
        k: v for k, v in os.environ.items() if k not in ("VIRTUAL_ENV", "UV_PROJECT_ENVIRONMENT")
    }
    sync = subprocess.run(
        ["uv", "sync"], cwd=scaffold, env=env, capture_output=True, text=True, timeout=600
    )
    assert sync.returncode == 0, sync.stderr[-2000:]
    collect = subprocess.run(
        ["uv", "run", "pytest", "--collect-only", "-q"],
        cwd=scaffold,
        env=env,
        capture_output=True,
        text=True,
        timeout=600,
    )
    assert collect.returncode == 0, (collect.stdout + collect.stderr)[-2000:]
    # The scaffold's own pytest config may print a tree (<Function ...>) instead of node ids,
    # so read the summary line, which is the same in both output styles.
    found = re.search(r"(\d+) tests? collected", collect.stdout)
    assert found and int(found.group(1)) >= 1, collect.stdout[-1000:]


def test_render_agent_scaffold(tmp_path):
    scaffold = _render(
        tmp_path,
        [
            Component(kind="agent_loop", name="Agent", description="the loop"),
            Component(kind="tool_search", name="Search", description="web search"),
            Component(kind="human_approval", name="Gate", description="every write is approved"),
        ],
        "agent",
        "Agent Demo",
    )
    recorded = _answers_file(scaffold)
    assert recorded["project_type"] == "agent"
    assert recorded["project_name"] == "Agent Demo"
    assert recorded["human_approval"] == "always"  # copier's own default is "sometimes"
    _scaffold_collects(scaffold)


def test_render_ml_scaffold(tmp_path):
    scaffold = _render(
        tmp_path,
        [Component(kind="ml_model", name="Model", description="a fitted classifier")],
        "ml",
        "Ml Demo",
    )
    recorded = _answers_file(scaffold)
    assert recorded["project_type"] == "ml_model"
    assert recorded["project_name"] == "Ml Demo"
    _scaffold_collects(scaffold)
