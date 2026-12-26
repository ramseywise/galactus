"""The two standard steps: score a partition, then run the drift monitor on it.

Drift is a signal, not a refusal: a drifted partition is a step that succeeded and recorded.
What does fail a step is a check that could not run: a reference that was asked for and is
missing, a feature with nothing to compare, a reference that overlaps the partition under
test. Only an explicit opt-out (`reference_path=None`) gives a `skipped` drift step.
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pandas as pd

from ml.api.batch import fingerprint_frame, score_partition
from ml.api.predict import ScoringService
from ml.monitoring.drift import FeatureDrift, compute_drift
from ml.pipeline.core import (
    PartitionTooSmallError,
    RunContext,
    Step,
    StepResult,
    atomic_write,
)
from ml.pipeline.lineage import sha256_file

DEFAULT_MIN_DRIFT_ROWS = 200


@dataclass
class PipelineConfig:
    """Everything the standard steps need. `min_partition_rows` and `reference_path` have no
    defaults on purpose: a floor and a reference are decisions, and `reference_path=None` is
    the explicit opt-out, not an omission."""

    service: ScoringService
    input_loader: Callable[[str], pd.DataFrame]
    id_column: str | None
    passthrough: Sequence[str]
    min_partition_rows: int
    reference_path: Path | None
    min_drift_rows: int = DEFAULT_MIN_DRIFT_ROWS
    ready_marker: str | None = None  # e.g. "data/{partition}._SUCCESS"
    reference_loader: Callable[[Path], pd.DataFrame] | None = None


def read_csv_frame(path: Path | str, id_column: str | None) -> pd.DataFrame:
    """The one CSV read site. The id column is read as text so `007` stays `007`."""
    return pd.read_csv(path, dtype={id_column: str} if id_column else None)


def csv_loader(template: str, id_column: str | None) -> Callable[[str], pd.DataFrame]:
    if "{partition}" not in template:
        raise ValueError("the input template must contain {partition}")
    return lambda partition: read_csv_frame(template.format(partition=partition), id_column)


def _carried(config: PipelineConfig) -> list[str]:
    return list(
        dict.fromkeys(([config.id_column] if config.id_column else []) + list(config.passthrough))
    )


def _clean(value: Any) -> Any:
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if hasattr(value, "item"):
        return _clean(value.item())
    return value


def _feature_row(f: FeatureDrift) -> dict[str, Any]:
    return {
        "feature": f.feature,
        "psi": _clean(f.psi),
        "ks_statistic": _clean(f.ks_statistic),
        "ks_pvalue": _clean(f.ks_pvalue),
        "severity": f.severity,
        "kind": f.kind,
    }


def _write_drift(out_dir: Path, partition: str, body: dict[str, Any]) -> None:
    # No timestamps: a rerun on the same inputs writes the same bytes.
    atomic_write(
        out_dir / "monitors" / partition / "drift.json",
        json.dumps(body, indent=1, sort_keys=True, allow_nan=False) + "\n",
    )


def score_step(config: PipelineConfig) -> Step:
    def run(partition: str, ctx: RunContext) -> StepResult:
        if config.ready_marker is not None:
            marker = Path(config.ready_marker.format(partition=partition))
            if not marker.exists():
                raise FileNotFoundError(f"ready marker {marker} is missing; input not complete")
        frame = config.input_loader(partition)
        if len(frame) < config.min_partition_rows:
            raise PartitionTooSmallError(
                f"partition {partition} has {len(frame)} rows, below the floor of "
                f"{config.min_partition_rows}; nothing was scored"
            )
        fingerprint = fingerprint_frame(frame)
        ctx.shared["frame_fingerprint"] = fingerprint
        score_partition(
            frame,
            service=config.service,
            out_dir=ctx.out_dir,
            partition=partition,
            id_column=config.id_column,
            passthrough=list(config.passthrough),
        )
        return StepResult(
            status="ok",
            input_fingerprints={"source:frame": fingerprint},
            model_version=config.service.metadata.version,
        )

    return Step(
        name="score",
        fn=run,
        inputs=("source:frame",),
        outputs=("scores/{partition}/scores.csv",),
    )


def drift_step(config: PipelineConfig) -> Step:
    def run(partition: str, ctx: RunContext) -> StepResult:
        service = config.service
        model_version = service.metadata.version
        if config.reference_path is None:
            _write_drift(
                ctx.out_dir,
                partition,
                {
                    "status": "skipped",
                    "reason": "no reference (explicit opt-out)",
                    "retrain_recommended": None,
                },
            )
            return StepResult(status="skipped", reason="no reference", model_version=model_version)
        ref_path = Path(config.reference_path)
        if not ref_path.is_file():
            raise FileNotFoundError(f"reference {ref_path} was requested and does not exist")
        reference = (
            config.reference_loader(ref_path)
            if config.reference_loader
            else read_csv_frame(ref_path, config.id_column)
        )
        current = config.input_loader(partition)
        current_fp = fingerprint_frame(current)
        expected = ctx.shared.get("frame_fingerprint")
        if expected is not None and expected != current_fp:
            raise RuntimeError("the input changed between the score step and the drift step")

        carried = _carried(config)
        ref_features = reference.drop(columns=[c for c in carried if c in reference.columns])
        cur_features = current.drop(columns=[c for c in carried if c in current.columns])

        # Leakage guards: a reference drawn from the partition under test compares it to itself.
        if config.id_column and config.id_column in reference.columns:
            shared_ids = set(reference[config.id_column]) & set(current[config.id_column])
            if shared_ids:
                raise ValueError(
                    f"reference and partition share {len(shared_ids)} value(s) of "
                    f"{config.id_column!r}; the reference must not contain the partition under test"
                )
        # Rounded: a CSV round trip does not reproduce every float bit, and exact equality
        # would then miss the very case this guard is for.
        if fingerprint_frame(ref_features.round(9)) == fingerprint_frame(cur_features.round(9)):
            raise ValueError("reference is the partition under test")

        features = list(service.metadata.feature_names)
        empty = [
            f
            for f in features
            if f in ref_features.columns
            and f in cur_features.columns
            and (ref_features[f].isna().all() or cur_features[f].isna().all())
        ]
        if empty:
            raise ValueError(f"feature(s) with no non-null value on one side: {empty}")

        scores_csv = ctx.out_dir / "scores" / partition / "scores.csv"
        current_predictions = pd.read_csv(scores_csv)["probability"]
        reference_predictions = service.score_frame(ref_features)["probability"]
        report = compute_drift(
            ref_features,
            cur_features,
            features=features,
            reference_predictions=reference_predictions,
            current_predictions=current_predictions,
        )
        computed = {f.feature for f in report.features}
        gap = [f for f in features if f not in computed]
        low_power = len(current) < config.min_drift_rows
        body: dict[str, Any] = {
            "status": "computed" if not gap else "failed",
            "n_reference": report.n_reference,
            "n_current": report.n_current,
            "low_power": low_power,
            "min_drift_rows": config.min_drift_rows,
            "retrain_recommended": None if (gap or low_power) else bool(report.retrain_recommended),
            "reason": report.reason,
            "missing_features": list(report.missing_features),
            "new_features": list(report.new_features),
            "features": [_feature_row(f) for f in report.features],
            "prediction_drift": _feature_row(report.prediction_drift)
            if report.prediction_drift is not None
            else None,
        }
        if gap:
            body["reason"] = f"drift not computed for feature(s): {gap}"
        _write_drift(ctx.out_dir, partition, body)
        if gap:
            raise ValueError(f"drift could not be computed for feature(s): {gap}")
        return StepResult(
            status="ok",
            input_fingerprints={
                "source:frame": current_fp,
                "source:reference": fingerprint_frame(reference),
                f"scores/{partition}/scores.csv": sha256_file(scores_csv),
            },
            model_version=model_version,
        )

    return Step(
        name="drift",
        fn=run,
        inputs=("source:frame", "source:reference", "scores/{partition}/scores.csv"),
        outputs=("monitors/{partition}/drift.json",),
    )


def standard_steps(config: PipelineConfig) -> list[Step]:
    return [score_step(config), drift_step(config)]
