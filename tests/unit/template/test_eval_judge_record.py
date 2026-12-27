"""Item 7 (record half) of #77: every judge grade says which judge produced it.

Loads the scaffold's `evals` package by path (the repo root has an unrelated
`evals/`), with the gateway stubbed. A fake client stands in for the model: no
network, no API key.
"""

from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path
from types import SimpleNamespace

import pytest

EVAL_DIR = (
    Path(__file__).resolve().parents[3] / "template/_scaffold/{{ py_project_root }}/{{ eval_root }}"
)

VERDICT = '{"score": 0.9, "is_correct": true, "reasoning": "fine", "dimensions": {"x": 1.0}}'


class _Client:
    def __init__(self, served: str | None = "claude-opus-5-5-20261201") -> None:
        self.served = served
        self.messages = SimpleNamespace(create=self._create)
        self.kwargs: dict = {}

    def _create(self, **kwargs):
        self.kwargs = kwargs
        response = SimpleNamespace(content=[SimpleNamespace(type="text", text=VERDICT)])
        if self.served is not None:
            response.model = self.served
        return response


@pytest.fixture
def evals(monkeypatch):
    def pkg(name: str, path: Path) -> None:
        mod = types.ModuleType(name)
        mod.__path__ = [str(path)]
        monkeypatch.setitem(sys.modules, name, mod)

    pkg("evals", EVAL_DIR)
    pkg("evals.graders", EVAL_DIR / "graders")
    pkg("evals.graders.judges", EVAL_DIR / "graders" / "judges")
    pkg("evals.graders.heuristic", EVAL_DIR / "graders" / "heuristic")
    loaded = {}
    for name, rel in (
        ("evals.models", "models.py"),
        ("evals.graders.judges.schema", "graders/judges/schema.py"),
        ("evals.graders.judges.base", "graders/judges/base.py"),
        ("evals.graders.judges.intent", "graders/judges/intent.py"),
        ("evals.graders.heuristic.intent", "graders/heuristic/intent.py"),
    ):
        spec = importlib.util.spec_from_file_location(name, EVAL_DIR / rel)
        mod = importlib.util.module_from_spec(spec)
        monkeypatch.setitem(sys.modules, name, mod)
        spec.loader.exec_module(mod)
        loaded[name] = mod
    return SimpleNamespace(
        **{
            k.rsplit(".", 1)[0].replace(".", "_") + "_" + k.rsplit(".", 1)[1]: v
            for k, v in loaded.items()
        }
    )


def _interaction(models):
    return models.EvalInteraction(
        id="i1", query="q", response="r", routed_to="billing", expected_intent="billing"
    )


def _gateway(monkeypatch, client):
    gateway = types.ModuleType("integrations.model.gateway")
    gateway.get_client = lambda: client
    for name in ("integrations", "integrations.model"):
        monkeypatch.setitem(sys.modules, name, types.ModuleType(name))
    monkeypatch.setitem(sys.modules, "integrations.model.gateway", gateway)


def test_judge_grade_records_who_judged(evals, monkeypatch):
    _gateway(monkeypatch, _Client())
    judge = evals.evals_graders_judges_intent.IntentJudge(model="judge-alias")
    result = judge.grade(_interaction(evals.evals_models))
    assert result.judge_model == "judge-alias"
    assert result.judge_model_served == "claude-opus-5-5-20261201"
    assert result.judge_version == judge.version
    assert len(result.judge_version) == 12
    # no temperature is sent, so none is claimed
    assert result.judge_temperature is None


def test_served_model_absent_is_none_not_a_guess(evals, monkeypatch):
    _gateway(monkeypatch, _Client(served=None))
    result = evals.evals_graders_judges_intent.IntentJudge(model="m").grade(
        _interaction(evals.evals_models)
    )
    assert result.judge_model == "m"
    assert result.judge_model_served is None


def test_version_changes_with_prompt_and_model(evals):
    judge_cls = evals.evals_graders_judges_intent.IntentJudge
    a = judge_cls(model="m1")
    assert a.version != judge_cls(model="m2").version

    class Edited(judge_cls):
        system_prompt = judge_cls.system_prompt + " Be stricter."

    assert Edited(model="m1").version != a.version


def test_no_temperature_is_sent(evals, monkeypatch):
    client = _Client()
    _gateway(monkeypatch, client)
    evals.evals_graders_judges_intent.IntentJudge(model="m").grade(_interaction(evals.evals_models))
    assert "temperature" not in client.kwargs


def test_heuristic_grade_leaves_judge_fields_none(evals):
    result = evals.evals_graders_heuristic_intent.grade(_interaction(evals.evals_models))
    assert result.grader == "heuristic"
    for field in ("judge_model", "judge_model_served", "judge_version", "judge_temperature"):
        assert getattr(result, field) is None


def test_old_records_still_load(evals):
    old = {
        "interaction_id": "i",
        "metric": "m",
        "grader": "judge",
        "is_correct": True,
        "score": 1.0,
    }
    assert evals.evals_models.GraderResult(**old).judge_model is None
