"""`run_classification` carries the slice table and the band only when asked, aggregates only."""

from __future__ import annotations

import logging

import numpy as np
import pandas as pd
import pytest
from ml.workflows import classification
from ml.workflows.classification import run_classification
from sklearn.datasets import load_breast_cancer, load_iris


@pytest.fixture(scope="module")
def cancer_frame() -> pd.DataFrame:
    frame = load_breast_cancer(as_frame=True).frame.rename(columns={"target": "malignant"})
    rng = np.random.default_rng(0)
    frame["segment"] = rng.choice(["north", "south", "east"], len(frame))
    return frame


KW = {"target": "malignant", "models": ["logistic"], "calibrate": False}


def test_slices_cover_every_row_once_per_column(cancer_frame):
    result = run_classification(
        cancer_frame, slice_by=["segment"], cost_fp=1.0, cost_fn=4.0, min_slice_count=20, **KW
    )
    table = result.models[0].error_slices
    assert table is not None
    assert sum(r.n for r in table.rows if r.column == "segment") == len(cancer_frame)
    assert sum(r.n for r in table.rows if r.column == "score_decile") == len(cancer_frame)
    assert result.not_produced == []


def test_band_pools_to_every_row(cancer_frame):
    result = run_classification(
        cancer_frame, review_cost=0.5, cost_fp=1.0, cost_fn=4.0, **KW
    )
    band = result.models[0].decision_band
    assert band is not None
    assert sum(b.n for b in band.bands) == len(cancer_frame)
    assert band.caveat


def test_neither_argument_changes_nothing(cancer_frame):
    result = run_classification(cancer_frame, cost_fp=1.0, cost_fn=4.0, **KW)
    model = result.models[0]
    assert model.error_slices is None and model.decision_band is None
    assert result.not_produced == []


def test_slice_by_without_costs_is_reported_and_warned_once(cancer_frame, caplog):
    with caplog.at_level(logging.WARNING, logger=classification.logger.name):
        result = run_classification(cancer_frame, slice_by=["segment"], **KW)
    assert result.models[0].error_slices is None
    warnings = [r for r in caplog.records if "cost_fp and cost_fn" in r.getMessage()]
    assert len(warnings) == 1
    assert result.not_produced and "cost_fp" in result.not_produced[0]["reason"]


def test_review_cost_without_costs_is_reported_not_dropped(cancer_frame):
    result = run_classification(cancer_frame, review_cost=0.5, **KW)
    assert result.models[0].decision_band is None
    assert [e["what"] for e in result.not_produced] == ["decision band for logistic"]


def test_bad_review_cost_raises_before_fitting(cancer_frame, monkeypatch):
    def boom(**_):
        raise AssertionError("a model was fitted")

    monkeypatch.setattr(classification, "_fit_one", boom)
    for bad in ({"review_cost": -1.0}, {"min_slice_count": 0}, {"slice_by": "segment"}):
        with pytest.raises(ValueError):
            run_classification(cancer_frame, cost_fp=1.0, cost_fn=4.0, **bad, **KW)
    iris = load_iris(as_frame=True).frame
    with pytest.raises(ValueError):
        run_classification(
            iris, target="target", output="multiclass", review_cost=0.5, cost_fp=1.0, cost_fn=4.0
        )


def test_wiring_with_non_range_index(cancer_frame):
    args = dict(slice_by=["segment"], review_cost=0.5, cost_fp=1.0, cost_fn=4.0,
                min_slice_count=20, **KW)
    plain = run_classification(cancer_frame, **args)
    gapped = cancer_frame.copy()
    gapped.index = np.random.default_rng(1).permutation(len(gapped)) * 3 + 11
    shuffled = run_classification(gapped, **args)
    assert plain.models[0].error_slices == shuffled.models[0].error_slices
    assert plain.models[0].decision_band == shuffled.models[0].decision_band
