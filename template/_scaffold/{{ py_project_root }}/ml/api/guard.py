"""The skew guard: one function that decides whether a frame may be scored.

Batch scoring and the online endpoint both call `check_frame` (through
`ScoringService`), so there is one definition of "this input is not what the model
was trained on" and one place a test can pin it. The checks, in order:

1. column names (`persistence.assert_schema`): every training feature is present;
2. no column the model was not trained on (a stray column on one path and not the
   other is how two paths drift apart);
3. dtype *kind* per column against the contract stored in the model sidecar:
   integer, float, bool, string, datetime. An integer column refuses a fractional
   float, a bool column refuses strings, and digit strings in a numeric column
   refuse. An integer column accepts a float column only when every value is whole,
   because JSON delivers `35` as an int and `35.0` as a float;
4. null policy from the stored contract (`ingest.check_contract`, row minimum
   ignored so one row can be scored): a column that had no nulls in training refuses
   a null.

Refusals raise `SchemaMismatchError` and name columns, never values. A sidecar with
no stored contract is an artifact fault, not client input, so it raises
`ArtifactContractMissingError` (not a `SchemaMismatchError`): the check cannot run,
so nothing is scored (contract 6).

Not checked: value ranges and distribution drift. A range needs a contract
extension; drift is a population statistic over a window and cannot refuse one row.
"""

from __future__ import annotations

import pandas as pd

from ml.ingest.contract import check_contract
from ml.persistence import ModelMetadata, SchemaMismatchError, assert_schema
from ml.schemas import DataContract


class ArtifactContractMissingError(ValueError):
    """The model sidecar carries no training contract, so the guard cannot run.

    A model saved before serving existed must be re-saved with
    `build_metadata(result, frame=...)`. Deliberately not a `SchemaMismatchError`:
    the client did nothing wrong.
    """


def stored_contract(metadata: ModelMetadata) -> DataContract:
    """The training contract from the sidecar, or raise `ArtifactContractMissingError`."""
    if metadata.contract is None:
        raise ArtifactContractMissingError(
            "the model sidecar has no stored training contract; re-save the model with "
            "build_metadata(result, frame=<training frame>) before serving it."
        )
    return DataContract.model_validate(metadata.contract)


def _declared_kind(dtype: str) -> str:
    text = dtype.lower()
    if text.startswith("bool"):
        return "bool"
    if text.startswith(("int", "uint")):
        return "int"
    if text.startswith("float"):
        return "float"
    if text.startswith("datetime"):
        return "datetime"
    return "string"


def _frame_kind(series: pd.Series) -> str | None:
    """Kind of the non-null values, or `None` when there are none to judge."""
    values = series.dropna()
    if values.empty:
        return None
    if pd.api.types.is_bool_dtype(values):
        return "bool"
    if pd.api.types.is_integer_dtype(values):
        return "int"
    if pd.api.types.is_float_dtype(values):
        return "float"
    if pd.api.types.is_datetime64_any_dtype(values):
        return "datetime"
    inferred = pd.api.types.infer_dtype(values.astype(object), skipna=True)
    return {
        "integer": "int",
        "floating": "float",
        "mixed-integer-float": "float",
        "decimal": "float",
        "boolean": "bool",
        "string": "string",
        "datetime": "datetime",
        "datetime64": "datetime",
        "date": "datetime",
    }.get(inferred, "mixed")


def _kind_problem(series: pd.Series, expected: str) -> str | None:
    got = _frame_kind(series)
    if got is None or got == expected:
        return None
    if expected == "float" and got == "int":
        return None
    if expected == "int" and got == "float":
        values = pd.to_numeric(series.dropna(), errors="coerce")
        if bool((values == values.round()).all()):
            return None
        return "expected int, got float with fractional values"
    return f"expected {expected}, got {got}"


def check_frame(df: pd.DataFrame, metadata: ModelMetadata) -> pd.DataFrame:
    """Return the model's feature frame, or raise. Never returns a partly checked frame."""
    assert_schema(df, metadata)
    contract = stored_contract(metadata)  # artifact fault before client fault

    features = list(metadata.feature_names)
    extra = [str(c) for c in df.columns if c not in features]
    if extra:
        raise SchemaMismatchError(f"frame has column(s) the model was not trained on: {extra[:10]}")

    frame = df[features]
    problems: list[str] = []
    for column in contract.columns:
        if column.name not in frame.columns:
            continue  # assert_schema already refused a missing feature
        issue = _kind_problem(frame[column.name], _declared_kind(column.dtype))
        if issue:
            problems.append(f"{column.name}: {issue}")

    nulls = check_contract(frame, contract.model_copy(update={"min_rows": 0}))
    problems.extend(f"{c}: {d}" for c, d in sorted(nulls.null_violations.items()))
    if problems:
        raise SchemaMismatchError("; ".join(sorted(problems)))

    # Numeric columns that arrived as object (ints beside None) are made numeric, so
    # a row scores the same whichever path built the frame.
    frame = frame.copy()
    for column in contract.columns:
        if _declared_kind(column.dtype) in ("int", "float") and frame[column.name].dtype == object:
            frame[column.name] = pd.to_numeric(frame[column.name])
    return frame
