"""The skew guard. Every refusal path has its own test; the claim is that a frame the
model was not trained on is refused before any probability exists."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from ml.api.guard import ArtifactContractMissingError, check_frame
from ml.ingest.contract import infer_contract
from ml.persistence import ModelMetadata, SchemaMismatchError


def _train() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "age": np.array([30, 41, 52, 63], dtype="int64"),
            "income": [1.5, 2.5, np.nan, 4.5],
            "flag": [True, False, True, False],
            "city": ["a", "b", "a", "c"],
        }
    )


@pytest.fixture
def metadata() -> ModelMetadata:
    train = _train()
    return ModelMetadata(
        feature_names=list(train.columns),
        contract=infer_contract(train).model_dump(mode="json"),
    )


def _row(**over) -> pd.DataFrame:
    row = {"age": 35, "income": 2.0, "flag": True, "city": "a"}
    row.update(over)
    return pd.DataFrame([row])


def test_a_clean_frame_passes(metadata):
    out = check_frame(_row(), metadata)
    assert list(out.columns) == metadata.feature_names


def test_a_missing_column_refuses(metadata):
    with pytest.raises(SchemaMismatchError, match="missing"):
        check_frame(_row().drop(columns="city"), metadata)


def test_a_string_in_a_numeric_column_refuses(metadata):
    with pytest.raises(SchemaMismatchError, match="age"):
        check_frame(_row(age="35"), metadata)


def test_a_fractional_float_in_an_int_column_refuses(metadata):
    with pytest.raises(SchemaMismatchError, match="age"):
        check_frame(_row(age=2.7), metadata)


def test_a_whole_float_in_an_int_column_passes(metadata):
    check_frame(_row(age=35.0), metadata)


def test_a_string_in_a_bool_column_refuses(metadata):
    with pytest.raises(SchemaMismatchError, match="flag"):
        check_frame(_row(flag="False"), metadata)


def test_a_null_in_a_non_nullable_column_refuses(metadata):
    with pytest.raises(SchemaMismatchError, match="age"):
        check_frame(_row(age=None), metadata)


def test_a_null_in_a_nullable_column_passes(metadata):
    check_frame(_row(income=None), metadata)


def test_the_refusal_names_columns_never_values(metadata):
    with pytest.raises(SchemaMismatchError) as caught:
        check_frame(_row(age="secret-value"), metadata)
    assert "secret-value" not in str(caught.value)


def test_an_extra_column_refuses(metadata):
    frame = _row().assign(extra=1)
    with pytest.raises(SchemaMismatchError, match="extra"):
        check_frame(frame, metadata)


def test_a_missing_contract_is_an_artifact_fault_not_a_schema_error():
    bare = ModelMetadata(feature_names=["age"])
    with pytest.raises(ArtifactContractMissingError) as caught:
        check_frame(pd.DataFrame({"age": [1]}), bare)
    assert not isinstance(caught.value, SchemaMismatchError)


def test_an_empty_frame_passes_the_guard(metadata):
    """No min-rows trip; `score_partition` is what refuses an empty partition."""
    assert check_frame(_row().iloc[0:0], metadata).empty


def test_an_object_column_of_ints_and_none_is_made_numeric(metadata):
    frame = _row(income=None)
    frame["income"] = frame["income"].astype(object)
    assert check_frame(frame, metadata)["income"].dtype.kind == "f"
