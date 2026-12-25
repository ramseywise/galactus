"""Batch scoring of one partition through the skew guard.

`score_partition` is a plain function: a frame, a model service, an output directory
and a partition name. It imports no runner and no clock, so whatever calls it (a
script, a runner, a loop over dates) calls the same code for a first run and a rerun.

Output, under `out_dir/scores/<partition>/`:

- `scores.csv`: one row per input row. Columns: `row_id`, `probability`, `decision`,
  `threshold`, `model_version`, `input_fingerprint`, then any `passthrough` columns.
  `row_id` is the `id_column` value, else the row's position; never random, so a rerun
  gives the same ids.
- `_status.json`: READ THIS FIRST. `status` is `scored` or `refused`. A refused run
  leaves the previous `scores.csv` in place, so the scores present may be stale; only
  `status == "scored"` says `scores.csv` belongs to the latest run.
- `scores.prev.csv`: the previous `scores.csv`. This is the whole retention: one prior
  version. A second bad rerun overwrites the last good copy.

Idempotent: the partition directory stays put and the files in it are replaced with
`os.replace` (atomic on one filesystem), so a rerun cannot double rows and two
concurrent runs leave one whole file rather than a torn one (last writer wins).

Refusals, all before `scores.csv` is touched:

- a frame the guard refuses (missing or extra column, wrong dtype kind, null in a
  column that had none in training): the whole partition is refused, no row is scored
  around it;
- a zero-row partition (`EmptyPartitionError`);
- a feature column that is 100% null, even where the column is nullable (a one-row
  request cannot show this; a partition can);
- a duplicate `id_column` value;
- a model sidecar with no stored contract (`ArtifactContractMissingError`): raised
  before the partition is read.

Distribution drift is not checked here: it is a population signal for a monitoring
job and is not a refusal criterion.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import uuid
from collections.abc import Sequence
from pathlib import Path

import pandas as pd

from ml.api.guard import stored_contract
from ml.api.predict import ScoringService
from ml.persistence import SchemaMismatchError

_PARTITION = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._=-]*$")
_OWN_COLUMNS = {
    "row_id",
    "probability",
    "decision",
    "threshold",
    "model_version",
    "input_fingerprint",
}


class EmptyPartitionError(ValueError):
    """A partition with zero rows is a broken extract, not an empty result."""


def fingerprint_frame(frame: pd.DataFrame) -> str:
    """sha256 of the frame's content, stable across reruns and column order."""
    ordered = frame.sort_index(axis=1)
    digest = hashlib.sha256(",".join(map(str, ordered.columns)).encode("utf-8"))
    digest.update(pd.util.hash_pandas_object(ordered, index=True).to_numpy().tobytes())
    return digest.hexdigest()


def _atomic_write(path: Path, text: str) -> None:
    tmp = path.with_name(f"{path.name}.tmp-{os.getpid()}-{uuid.uuid4().hex}")
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _write_status(directory: Path, status: dict) -> None:
    _atomic_write(directory / "_status.json", json.dumps(status, indent=1, sort_keys=True) + "\n")


def score_partition(
    frame: pd.DataFrame,
    *,
    service: ScoringService,
    out_dir: Path | str,
    partition: str,
    id_column: str | None = None,
    passthrough: Sequence[str] = (),
) -> Path:
    """Score one partition and return the path of `scores.csv`. See the module docstring."""
    stored_contract(service.metadata)  # artifact fault: raised before the partition is read
    if not _PARTITION.match(partition):
        raise ValueError("partition must be a plain name: letters, digits, '.', '_', '=', '-'")
    if frame.empty:
        # A re-run that finds nothing must not leave the last run's "scored" status standing.
        previous = Path(out_dir) / "scores" / partition
        if previous.exists():
            _write_status(
                previous,
                {
                    "status": "refused",
                    "reason": "the partition has zero rows",
                    "model_version": service.model_version,
                },
            )
        raise EmptyPartitionError("the partition has zero rows; nothing was written.")
    clash = _OWN_COLUMNS & set(map(str, passthrough))
    if clash:
        raise ValueError(f"passthrough columns clash with output columns: {sorted(clash)}")

    directory = Path(out_dir) / "scores" / partition
    directory.mkdir(parents=True, exist_ok=True)
    model_version = service.model_version

    carried = ([id_column] if id_column else []) + list(passthrough)
    absent = [c for c in carried if c not in frame.columns]
    if absent:
        reason = f"declared id/passthrough column(s) missing: {absent}"
        _write_status(
            directory, {"status": "refused", "reason": reason, "model_version": model_version}
        )
        raise SchemaMismatchError(reason)

    try:
        if id_column is not None and frame[id_column].duplicated().any():
            raise SchemaMismatchError(f"id column {id_column!r} has duplicate values")
        features = frame.drop(columns=list(dict.fromkeys(carried)))
        in_model = [c for c in service.metadata.feature_names if c in features.columns]
        all_null = [c for c in in_model if features[c].isna().all()]
        if all_null:
            raise SchemaMismatchError(f"feature column(s) are 100% null: {all_null}")
        decisions = service.score(features)  # the guard runs inside, before any probability
    except SchemaMismatchError as exc:
        _write_status(
            directory, {"status": "refused", "reason": str(exc), "model_version": model_version}
        )
        raise

    fingerprint = fingerprint_frame(frame)
    out = pd.DataFrame(
        {
            "row_id": frame[id_column].to_numpy() if id_column else range(len(frame)),
            "probability": [d.probability for d in decisions],
            "decision": [d.decision for d in decisions],
            "threshold": [d.threshold for d in decisions],
            "model_version": model_version,
            "input_fingerprint": fingerprint,
        }
    )
    for column in passthrough:
        out[column] = frame[column].to_numpy()

    target = directory / "scores.csv"
    tmp = directory / f"scores.csv.tmp-{os.getpid()}-{uuid.uuid4().hex}"
    try:
        out.to_csv(tmp, index=False)
        if target.exists():
            shutil.copy2(target, directory / "scores.prev.csv")
        os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)

    _write_status(
        directory,
        {
            "status": "scored",
            "model_version": model_version,
            "input_fingerprint": fingerprint,
            "rows": len(out),
            "null_rates": {str(c): float(features[c].isna().mean()) for c in features.columns},
        },
    )
    return target
