"""Step 1 of the deep-tabular slice: the seed reaches the factories, and the
`class_weight` no-op is pinned so that fixing it is a decision made on purpose."""

from __future__ import annotations

import pytest
from sklearn.datasets import load_breast_cancer

import ml.workflows.classification as classification_module
from ml.selection.registry import get_models
from ml.workflows import run_classification


@pytest.fixture(scope="module")
def cancer_frame():
    frame = load_breast_cancer(as_frame=True).frame.copy()
    return frame.rename(columns={"target": "malignant"})


def test_seed_reaches_the_factories(cancer_frame, monkeypatch):
    seen: list[dict] = []
    real = classification_module.get_models

    def spy(*args, **overrides):
        seen.append(dict(overrides))
        return real(*args, **overrides)

    monkeypatch.setattr(classification_module, "get_models", spy)
    run_classification(cancer_frame, target="malignant", seed=7, models=["logistic"], n_splits=3)
    assert seen, "run_classification did not call get_models"
    assert seen[0].get("random_state") == 7


def test_no_registered_classifier_weights_classes():
    """Pins the `class_weight` no-op (plan Decision A): every registered classifier is
    unweighted, so `sampling="class_weight"` changes nothing for any of them.

    This test is to be rewritten, not deleted, by the slice that fixes it."""
    for name, model in get_models(family="classification", output="binary").items():
        params = model.get_params()
        assert params.get("class_weight") is None, name
        assert params.get("auto_class_weights") is None, name
