"""Serving edge — applying a threshold policy to incoming rows.

The claims worth pinning are refusals: scoring a frame the guard has not passed,
and applying a probability threshold to a model that emits only hard labels. Both
are silent-wrong-answer bugs if allowed through.

Changed on purpose (Ramsey, 2026-12-25, template-ml-serving plan): a service with no
chosen operating point used to refuse to start. It now serves the probability with
`decision == "none"`, because inventing a threshold would break the rule that code
counts and the model does not guess, and credit has no cost ratio yet (gate 1a).
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest
from sklearn.linear_model import LogisticRegression
from sklearn.svm import SVC

from ml.api import Decision, ScoringService, artifact_path
from ml.ingest.contract import infer_contract
from ml.persistence import ModelMetadata, SchemaMismatchError
from ml.schemas import OperatingPoint, ThresholdPolicy

SEED = 42


@pytest.fixture
def fitted_estimator():
    rng = np.random.default_rng(SEED)
    x = pd.DataFrame({"a": np.concatenate([rng.normal(0, 1, 50), rng.normal(4, 1, 50)])})
    y = pd.Series([0] * 50 + [1] * 50)
    return LogisticRegression(max_iter=1000).fit(x, y), x


@pytest.fixture
def metadata(fitted_estimator):
    _, x = fitted_estimator
    return ModelMetadata(
        feature_names=["a"],
        model_name="logreg",
        trained_at="2026-12-25T00:00:00+00:00",
        model_sha256="abcdef0123456789",
        contract=infer_contract(x).model_dump(mode="json"),
    )


@pytest.fixture
def policy():
    point = OperatingPoint(threshold=0.5, precision=0.8, recall=0.7, coverage=0.5)
    return ThresholdPolicy(method="sigmoid", points=(point,), selected=point)


def test_no_operating_point_serves_the_probability_with_decision_none(fitted_estimator, metadata):
    """No threshold is invented: the reply says no decision was made, which is not
    the same as "not flagged"."""
    estimator, x = fitted_estimator

    decisions = ScoringService(estimator, metadata, ThresholdPolicy()).score(x)

    assert all(d.decision == "none" and d.threshold is None for d in decisions)
    assert all(0.0 <= d.probability <= 1.0 for d in decisions)
    assert all(d.calibrated is False for d in decisions)


def test_scoring_applies_the_selected_threshold(fitted_estimator, policy, metadata):
    estimator, x = fitted_estimator

    decisions = ScoringService(estimator, metadata, policy).score(x)

    assert len(decisions) == len(x)
    assert all(isinstance(d, Decision) for d in decisions)
    assert all((d.decision == "flag") == (d.probability >= 0.5) for d in decisions)


def test_a_decision_records_the_threshold_that_made_it(fitted_estimator, policy, metadata):
    """A stored boolean whose threshold is unknown cannot be audited after the
    policy changes."""
    estimator, x = fitted_estimator

    decision = ScoringService(estimator, metadata, policy).score(x.head(1))[0]

    assert decision.threshold == 0.5
    assert decision.model_version == metadata.version


def test_the_version_never_falls_back_to_settings(fitted_estimator, metadata, monkeypatch):
    monkeypatch.setenv("ML_MODEL_VERSION", "from-settings")
    estimator, _ = fitted_estimator

    assert ScoringService(estimator, metadata).model_version == metadata.version
    assert "from-settings" not in metadata.version


def test_a_policy_that_differs_from_the_recorded_threshold_is_refused(
    fitted_estimator, policy, metadata
):
    estimator, _ = fitted_estimator
    recorded = ModelMetadata(**{**metadata.__dict__, "threshold": 0.3})

    with pytest.raises(ValueError, match="differs"):
        ScoringService(estimator, recorded, policy)


def test_a_hard_label_model_is_refused(policy, metadata):
    """A threshold applied to a 0/1 label is meaningless — better to refuse than
    to silently compare a label against 0.5."""
    rng = np.random.default_rng(SEED)
    x = pd.DataFrame({"a": rng.normal(0, 1, 40)})
    y = pd.Series([0] * 20 + [1] * 20)
    estimator = SVC(probability=False).fit(x, y)

    with pytest.raises(TypeError, match="predict_proba"):
        ScoringService(estimator, metadata, policy).score(x)


def test_a_schema_broken_frame_is_refused_before_predict_proba(metadata):
    class Boom:
        def predict_proba(self, frame):
            raise AssertionError("predict_proba must not be reached")

    with pytest.raises(SchemaMismatchError):
        ScoringService(Boom(), metadata).score(pd.DataFrame({"b": [1.0]}))


def test_a_nan_probability_raises(metadata):
    class Nan:
        def predict_proba(self, frame):
            return np.full((len(frame), 2), np.nan)

    with pytest.raises(ValueError, match="NaN"):
        ScoringService(Nan(), metadata).score(pd.DataFrame({"a": [1.0]}))


def test_a_stricter_threshold_flags_no_more_rows(fitted_estimator, metadata):
    """Monotonicity — raising the bar cannot flag more rows. Cheap to state,
    and it catches an inverted comparison."""
    estimator, x = fitted_estimator

    def flagged_at(threshold: float) -> int:
        point = OperatingPoint(threshold=threshold, precision=0.8, recall=0.7, coverage=0.5)
        service = ScoringService(
            estimator, metadata, ThresholdPolicy(points=(point,), selected=point)
        )
        return sum(d.decision == "flag" for d in service.score(x))

    assert flagged_at(0.9) <= flagged_at(0.5) <= flagged_at(0.1)


def test_artifact_path_is_versioned(monkeypatch):
    """Two runs must not overwrite each other's artifacts."""
    monkeypatch.setenv("ML_MODEL_VERSION", "v9")

    path = artifact_path("model.joblib", version="v9")

    assert "v9" in str(path)
    assert path.name == "model.joblib"
