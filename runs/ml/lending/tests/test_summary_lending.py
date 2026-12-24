"""`summarise` on a stub result: no toolkit, no fit."""

from __future__ import annotations

import json
from types import SimpleNamespace as Ns

import pytest

from summary import summarise


def _result(beats: bool | None) -> Ns:
    def model(name: str, *, is_baseline: bool) -> Ns:
        return Ns(
            name=name,
            is_baseline=is_baseline,
            metrics=Ns(average_precision=0.6, roc_auc=0.7, prevalence=0.4, brier_score=0.2),
            fit_seconds=1.0,
            calibration=None,
            threshold=None,
        )

    baseline, best = model("logistic", is_baseline=True), model("catboost", is_baseline=False)
    return Ns(
        n_rows=100,
        n_features=5,
        sampling="class_weight",
        class_balance={"0": 60, "1": 40},
        split_plan=Ns(kind="stratified_group", n_splits=5),
        skipped=[],
        beats_baseline=lambda: beats,
        models=[baseline, best],
        baseline=baseline,
        best=best,
    )


@pytest.mark.parametrize("beats", [True, False, None])
def test_beats_baseline_is_the_verdict_not_the_method(tmp_path, beats):
    """CR-001: the summary once stored the bound method, and `json.dumps(default=str)`
    hid it as a string. No `default=` here, so anything not JSON-native fails."""
    summary = summarise(_result(beats), out=tmp_path / "report.html")
    assert summary["beats_baseline"] is beats
    assert json.loads(json.dumps(summary))["beats_baseline"] is beats
