"""Credit through both serving paths: same score, same refusals.

Dry-run frame, logistic only (no optional dependency). Parity compares batch and online
with `abs(a - b) <= 1e-12`, not `==`: BLAS can differ in the last bit with the shape of
the batch. Catboost and mlp parity is not tested here.
"""

from __future__ import annotations

import json

import pandas as pd
import pytest
from fastapi.testclient import TestClient

pytest.importorskip("sklearn")

from ml.api.batch import score_partition
from ml.api.online import create_app
from ml.api.predict import ScoringService
from ml.persistence import SchemaMismatchError, load_model

import credit_frame as cf
import credit_synthetic

TOKEN = "test-token"


@pytest.fixture(scope="module")
def trained(tmp_path_factory):
    import importlib.util
    import sys
    from pathlib import Path

    src = Path(__file__).resolve().parents[1] / "src"
    saved = list(sys.path)
    try:
        spec = importlib.util.spec_from_file_location("credit_run_for_serve", src / "run.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        written = module.main(["--dry-run"])
    finally:
        sys.path[:] = saved
    return written.parent / "model" / "model.joblib"


@pytest.fixture
def features() -> pd.DataFrame:
    df = cf.prepare_frame(credit_synthetic.raw_frame(7)).drop(columns=[cf.TARGET])
    return df.head(25).reset_index(drop=True)


@pytest.fixture
def client(trained, monkeypatch):
    monkeypatch.setenv("ML_SERVE_TOKEN", TOKEN)
    return TestClient(create_app(trained), raise_server_exceptions=False)


def _online(client, frame: pd.DataFrame):
    rows = json.loads(frame.to_json(orient="records"))
    return client.post("/score", json={"rows": rows}, headers={"Authorization": f"Bearer {TOKEN}"})


def test_the_saved_model_is_a_full_refit_with_a_stored_contract(trained, features):
    pipeline, metadata = load_model(trained)
    assert metadata.contract is not None
    assert pipeline.n_features_in_ == len(metadata.feature_names)
    assert pipeline.predict_proba(features[metadata.feature_names]).shape == (len(features), 2)


def test_batch_and_online_give_the_same_score_for_the_same_row(trained, features, client, tmp_path):
    service = ScoringService.from_artifact(trained)
    path = score_partition(features, service=service, out_dir=tmp_path, partition="d1")
    batch = pd.read_csv(path)

    reply = _online(client, features.iloc[[3]])
    assert reply.status_code == 200
    body = reply.json()

    assert abs(body["scores"][0]["probability"] - batch.loc[3, "probability"]) <= 1e-12
    assert body["model_version"] == batch.loc[3, "model_version"] == service.model_version
    assert body["scores"][0]["decision"] == "none" == batch.loc[3, "decision"]
    assert body["scores"][0]["threshold"] is None
    assert body["scores"][0]["calibrated"] is False


def test_a_row_with_a_column_dropped_is_refused_on_both_paths(trained, features, client, tmp_path):
    broken = features.drop(columns=[features.columns[0]])
    service = ScoringService.from_artifact(trained)

    with pytest.raises(SchemaMismatchError):
        score_partition(broken, service=service, out_dir=tmp_path, partition="d1")
    assert not (tmp_path / "scores" / "d1" / "scores.csv").exists()

    reply = _online(client, broken.head(1))
    assert reply.status_code == 422


def test_a_standin_run_saves_no_model(credit_run, monkeypatch, tmp_path):
    monkeypatch.setattr(credit_run, "MODELS_ROOT", tmp_path / "models")
    # The stand-in CSV is gitignored and absent on CI. This test checks the control flow
    # (a standin run returns before any save), not the data, so feed it the synthetic twin.
    monkeypatch.setattr(
        credit_run, "load_standin", lambda: cf.prepare_frame(credit_synthetic.raw_frame(0))
    )
    credit_run.main(["--frame", "standin", "--models", "logistic"])
    assert not (tmp_path / "models").exists()
