"""Batch scoring through the guard: idempotent, refuses whole, says when scores are stale."""

from __future__ import annotations

import json

import numpy as np
import pandas as pd
import pytest
from sklearn.linear_model import LogisticRegression

from ml.api import ArtifactContractMissingError, ScoringService
from ml.api.batch import EmptyPartitionError, fingerprint_frame, score_partition
from ml.ingest.contract import infer_contract
from ml.persistence import ModelMetadata, SchemaMismatchError


@pytest.fixture
def train() -> pd.DataFrame:
    rng = np.random.default_rng(0)
    return pd.DataFrame({"a": rng.normal(size=60), "b": rng.integers(0, 5, size=60)})


@pytest.fixture
def service(train) -> ScoringService:
    y = (train["a"] > 0).astype(int)
    model = LogisticRegression().fit(train, y)
    meta = ModelMetadata(
        feature_names=["a", "b"],
        model_name="m",
        trained_at="t",
        model_sha256="0123456789abcdef",
        contract=infer_contract(train).model_dump(mode="json"),
    )
    return ScoringService(model, meta)


def _frame(n: int = 5) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "id": [f"r{i}" for i in range(n)],
            "a": np.linspace(-1, 1, n),
            "b": np.arange(n) % 5,
            "note": ["x"] * n,
        }
    )


def _run(service, tmp_path, frame=None, partition="2026-12-25", **kw):
    return score_partition(
        _frame() if frame is None else frame,
        service=service,
        out_dir=tmp_path,
        partition=partition,
        id_column="id",
        passthrough=["note"],
        **kw,
    )


def test_a_rerun_is_byte_identical_with_no_extra_rows(service, tmp_path):
    path = _run(service, tmp_path)
    first = path.read_bytes()
    _run(service, tmp_path)
    assert path.read_bytes() == first
    assert len(pd.read_csv(path)) == 5


def test_a_rerun_keeps_one_previous_copy(service, tmp_path):
    path = _run(service, tmp_path)
    first = path.read_bytes()
    _run(service, tmp_path, frame=_frame().assign(a=lambda d: d["a"] * 0.5))
    assert (path.parent / "scores.prev.csv").read_bytes() == first


def test_output_carries_version_fingerprint_and_ids(service, tmp_path):
    out = pd.read_csv(_run(service, tmp_path))
    assert list(out["row_id"]) == [f"r{i}" for i in range(5)]
    assert set(out["model_version"]) == {service.model_version}
    assert set(out["input_fingerprint"]) == {fingerprint_frame(_frame())}
    assert set(out["decision"]) == {"none"}
    assert "note" in out.columns


def test_changed_input_changes_the_fingerprint():
    changed = _frame().assign(a=lambda d: d["a"] + 1e-6)
    assert fingerprint_frame(_frame()) != fingerprint_frame(changed)
    assert fingerprint_frame(_frame()) == fingerprint_frame(_frame()[["note", "b", "a", "id"]])


def test_positional_ids_are_reproducible(service, tmp_path):
    frame = _frame().drop(columns=["id", "note"])
    one = score_partition(frame, service=service, out_dir=tmp_path / "1", partition="p")
    two = score_partition(frame, service=service, out_dir=tmp_path / "2", partition="p")
    assert pd.read_csv(one)["row_id"].tolist() == list(range(5))
    assert one.read_bytes() == two.read_bytes()


def test_a_refusal_after_success_leaves_scores_and_marks_status_refused(service, tmp_path):
    path = _run(service, tmp_path)
    before = path.read_bytes()
    with pytest.raises(SchemaMismatchError):
        _run(service, tmp_path, frame=_frame().assign(a="oops"))
    assert path.read_bytes() == before
    status = json.loads((path.parent / "_status.json").read_text())
    assert status["status"] == "refused"
    assert "oops" not in status["reason"]


def test_the_partition_is_refused_whole_for_one_bad_row(service, tmp_path):
    frame = _frame()
    frame.loc[2, "a"] = None  # `a` had no nulls in training
    with pytest.raises(SchemaMismatchError):
        _run(service, tmp_path, frame=frame)
    assert not (tmp_path / "scores" / "2026-12-25" / "scores.csv").exists()


def test_two_partitions_do_not_touch_each_other(service, tmp_path):
    one = _run(service, tmp_path, partition="p1")
    snapshot = one.read_bytes()
    _run(service, tmp_path, partition="p2", frame=_frame(3))
    assert one.read_bytes() == snapshot


def test_an_empty_partition_is_refused_and_writes_nothing(service, tmp_path):
    with pytest.raises(EmptyPartitionError):
        _run(service, tmp_path, frame=_frame().iloc[0:0])
    assert not (tmp_path / "scores").exists()


def test_an_empty_rerun_marks_the_stale_status_refused(service, tmp_path):
    path = _run(service, tmp_path)
    with pytest.raises(EmptyPartitionError):
        _run(service, tmp_path, frame=_frame().iloc[0:0])
    assert json.loads((path.parent / "_status.json").read_text())["status"] == "refused"


def test_a_missing_passthrough_rerun_marks_the_stale_status_refused(service, tmp_path):
    path = _run(service, tmp_path)
    with pytest.raises(SchemaMismatchError):
        _run(service, tmp_path, frame=_frame().drop(columns=["note"]))
    assert json.loads((path.parent / "_status.json").read_text())["status"] == "refused"


def test_an_all_null_nullable_column_refuses_in_batch(train, tmp_path):
    train = train.assign(b=lambda d: d["b"].astype(float).where(d.index > 0))
    meta = ModelMetadata(
        feature_names=["a", "b"],
        model_name="m",
        trained_at="t",
        contract=infer_contract(train).model_dump(mode="json"),
    )
    model = LogisticRegression().fit(train.fillna(0), (train["a"] > 0).astype(int))
    service = ScoringService(model, meta)
    with pytest.raises(SchemaMismatchError, match="100% null"):
        _run(service, tmp_path, frame=_frame().assign(b=np.nan))


def test_a_duplicate_id_refuses(service, tmp_path):
    with pytest.raises(SchemaMismatchError, match="duplicate"):
        _run(service, tmp_path, frame=_frame().assign(id="same"))


def test_an_extra_undeclared_column_refuses(service, tmp_path):
    with pytest.raises(SchemaMismatchError, match="extra"):
        _run(service, tmp_path, frame=_frame().assign(extra=1))


def test_a_pre_serving_sidecar_raises_the_artifact_error_not_a_schema_error(tmp_path):
    bare = ScoringService(object(), ModelMetadata(feature_names=["a"]))
    with pytest.raises(ArtifactContractMissingError):
        score_partition(_frame(), service=bare, out_dir=tmp_path, partition="p")
    assert not (tmp_path / "scores").exists()


def test_a_partition_name_cannot_escape_the_output_directory(service, tmp_path):
    with pytest.raises(ValueError, match="partition"):
        _run(service, tmp_path, partition="../evil")
