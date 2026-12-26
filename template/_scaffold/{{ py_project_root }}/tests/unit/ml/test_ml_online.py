"""The online endpoint: auth, the skew guard, the caps, the error body, the route list.

Route enumeration (`app-boundaries.md` 2.2) walks `app.routes`. What it cannot see: a
guard that is called but whose result is ignored, or one behind a branch. That is why
each route is also sent a real request with no token.
"""

from __future__ import annotations

import json

import numpy as np
import pandas as pd
import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from ml.api.auth import require_token
from ml.api.online import create_app
from ml.ingest.contract import infer_contract
from ml.persistence import ModelMetadata, save_model

TOKEN = "s3cret-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture
def model_path(tmp_path):
    rng = np.random.default_rng(1)
    x = pd.DataFrame({"a": rng.normal(size=80), "b": rng.integers(0, 5, size=80)})
    pipe = make_pipeline(StandardScaler(), LogisticRegression()).fit(x, (x["a"] > 0).astype(int))
    meta = ModelMetadata(
        feature_names=["a", "b"],
        model_name="m",
        trained_at="t",
        contract=infer_contract(x).model_dump(mode="json"),
    )
    return save_model(pipe, tmp_path / "model.joblib", metadata=meta)


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setenv("ML_SERVE_TOKEN", TOKEN)
    monkeypatch.delenv("ML_SERVE_MAX_ROWS", raising=False)
    monkeypatch.delenv("ML_SERVE_MAX_BODY_BYTES", raising=False)


@pytest.fixture
def client(model_path, env):
    return TestClient(create_app(model_path), raise_server_exceptions=False)


ROW = {"a": 0.3, "b": 2}


def _post(client, rows=None, headers=AUTH, **kw):
    return client.post(
        "/score", json={"rows": [ROW] if rows is None else rows}, headers=headers, **kw
    )


def test_a_valid_request_scores_and_carries_the_version(client):
    reply = _post(client)
    assert reply.status_code == 200
    body = reply.json()
    assert body["model_version"].startswith("m-t-")
    assert body["scores"][0]["decision"] == "none"
    assert body["scores"][0]["calibrated"] is False
    assert 0 <= body["scores"][0]["probability"] <= 1


def test_no_token_header_is_401(client):
    assert _post(client, headers={}).status_code == 401


def test_a_wrong_token_is_401(client):
    assert _post(client, headers={"Authorization": "Bearer nope"}).status_code == 401


def test_an_empty_bearer_is_401(client):
    assert _post(client, headers={"Authorization": "Bearer "}).status_code == 401


def test_a_non_ascii_header_is_401_never_500(client):
    reply = client.post(
        "/score",
        content=json.dumps({"rows": [ROW]}),
        headers={"Authorization": "Bearer caf\u00e9".encode("latin-1")},
    )
    assert reply.status_code == 401


def test_a_basic_scheme_is_401(client):
    assert _post(client, headers={"Authorization": f"Basic {TOKEN}"}).status_code == 401


@pytest.mark.parametrize("value", [None, "", "   "])
def test_an_unset_empty_or_blank_token_is_503_even_for_an_empty_bearer(
    model_path, monkeypatch, value
):
    if value is None:
        monkeypatch.delenv("ML_SERVE_TOKEN", raising=False)
    else:
        monkeypatch.setenv("ML_SERVE_TOKEN", value)
    client = TestClient(create_app(model_path), raise_server_exceptions=False)
    assert _post(client).status_code == 503
    assert _post(client, headers={"Authorization": "Bearer "}).status_code == 503
    assert _post(client, headers={"Authorization": "Bearer x"}).status_code == 503


def test_a_skewed_row_is_422_and_predict_proba_is_not_called(client, monkeypatch):
    def boom(*_a, **_k):
        raise AssertionError("predict_proba reached")

    monkeypatch.setattr(client.app.state.service.estimator, "predict_proba", boom)
    reply = _post(client, rows=[{"a": "text", "b": 2}])
    assert reply.status_code == 422
    assert "a" in reply.json()["detail"]
    assert "text" not in reply.text


def test_a_missing_key_is_422(client):
    assert _post(client, rows=[{"a": 0.3}]).status_code == 422


def test_an_unknown_key_is_422_naming_it(client):
    reply = _post(client, rows=[{**ROW, "zzz": 1}])
    assert reply.status_code == 422
    assert "zzz" in reply.json()["detail"]


def test_unknown_top_level_key_is_422(client):
    reply = client.post("/score", json={"rows": [ROW], "extra": 1}, headers=AUTH)
    assert reply.status_code == 422


def test_zero_rows_and_too_many_rows_are_422(client):
    assert _post(client, rows=[]).status_code == 422
    assert _post(client, rows=[ROW] * 101).status_code == 422


def test_an_oversized_body_is_refused(model_path, env, monkeypatch):
    monkeypatch.setenv("ML_SERVE_MAX_BODY_BYTES", "200")
    client = TestClient(create_app(model_path), raise_server_exceptions=False)
    assert _post(client, rows=[ROW] * 50).status_code == 413


def test_a_wrong_typed_value_is_not_echoed_in_the_422(client):
    reply = _post(client, rows=[{"a": [1, 2], "b": {"k": "sentinel-value"}}])
    assert reply.status_code == 422
    assert "sentinel-value" not in reply.text


def test_an_internal_error_has_no_exception_text(client, monkeypatch):
    def boom(*_a, **_k):
        raise RuntimeError("secret internal detail")

    monkeypatch.setattr(client.app.state.service.estimator, "predict_proba", boom)
    reply = _post(client)
    assert reply.status_code == 500
    assert reply.json() == {"detail": "internal error"}


def test_startup_refuses_without_a_model_path(env, monkeypatch):
    monkeypatch.delenv("ML_SERVE_MODEL_PATH", raising=False)
    with pytest.raises(RuntimeError, match="model path"):
        create_app()


def test_startup_refuses_a_missing_artifact(env, tmp_path):
    with pytest.raises(FileNotFoundError):
        create_app(tmp_path / "absent.joblib")


def test_startup_refuses_a_pre_serving_sidecar(env, tmp_path, model_path):
    from ml.api.guard import ArtifactContractMissingError

    sidecar = model_path.with_name("model.metadata.json")
    data = json.loads(sidecar.read_text())
    data["contract"] = None
    sidecar.write_text(json.dumps(data))
    with pytest.raises(ArtifactContractMissingError):
        create_app(model_path)


def test_serve_settings_reject_unknown_dotenv_keys(tmp_path, monkeypatch):
    from ml.config import ServeSettings

    (tmp_path / ".env").write_text("ML_SERVE_TOKN=x\n")
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ValueError, match="ML_SERVE_TOKN"):
        ServeSettings()


def test_every_route_is_guarded_and_refuses_an_unauthenticated_request(client):
    routes = [r for r in client.app.routes if isinstance(r, APIRoute)]
    assert [r.path for r in routes] == ["/score"]
    for route in routes:
        deps = [d.call for d in route.dependant.dependencies]
        assert require_token in deps, f"{route.path} has no token guard"
    assert {r.path for r in client.app.routes} == {"/score"}  # no docs or openapi route
    for route in routes:
        reply = client.request(next(iter(route.methods)), route.path, json={"rows": [ROW]})
        assert reply.status_code in (401, 503)


def test_scoring_runs_off_the_event_loop(client, monkeypatch):
    import asyncio

    from ml.api.predict import ScoringService

    seen = []
    real = ScoringService.score

    def spy(self, frame):
        try:
            asyncio.get_running_loop()
            seen.append("on the event loop")
        except RuntimeError:
            seen.append("off the event loop")
        return real(self, frame)

    monkeypatch.setattr(ScoringService, "score", spy)
    assert _post(client).status_code == 200
    assert seen == ["off the event loop"]
