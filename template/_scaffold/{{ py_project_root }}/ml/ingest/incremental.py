"""Incremental ingest with a stored high watermark.

`read_incremental` reads rows whose cursor is past the stored mark, checks them
against the contract, and returns an `IncrementalBatch`. **It never saves the mark.**
The caller writes the batch downstream and only then calls `WatermarkStore.commit`.
That ordering is the guarantee: delivery is **at-least-once, provided the caller
commits after writing**. A caller that raises between the read and the commit sees the
same rows again on the next run; a caller that commits before writing can lose them.

Properties (tested):

- a rerun with no new rows returns an empty batch and leaves the mark file untouched;
- a failed read or failed contract check leaves the mark unchanged;
- a corrupt mark file raises `WatermarkCorruptError` (a missing file is a first run, an
  empty or garbled one is corruption, and they are kept distinct);
- `commit` refuses a mark lower than the stored one (`WatermarkRegressionError`);
- the cursor column must exist and hold no nulls or NaN, or the read is refused;
- writes go to a temp file in the same directory, are fsynced, then `os.replace`d.

Known limits, deliberately not solved here:

- **Single writer, no lock.** Two concurrent runs of one connector can both read the
  same rows and race on the commit.
- **Late commits.** The read is a strict `cursor > mark`; a row committed at the source
  later with a cursor at or below the mark is never seen. Add an overlap window if a
  source shows this.
- **Hard deletes are invisible.** A deleted row never appears past the mark.
"""

from __future__ import annotations

import json
import math
import os
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from ml.ingest.contract import DataContractError
from ml.ingest.readers import check_frame
from ml.schemas import DataContract


class WatermarkCorruptError(RuntimeError):
    """The stored watermark exists but cannot be parsed."""


class WatermarkRegressionError(RuntimeError):
    """A commit tried to move the mark backwards."""


class WatermarkStore:
    """One JSON file, `{directory}/{name}.watermark.json`, holding `{"mark": value}`."""

    def __init__(self, directory: Path, name: str) -> None:
        if not name or "/" in name or "\\" in name or name.startswith("."):
            raise ValueError(f"invalid watermark name: {name!r}")
        self.directory = Path(directory)
        self.path = self.directory / f"{name}.watermark.json"

    def load(self) -> Any | None:
        """The stored mark, or None on a first run (file absent)."""
        if not self.path.exists():
            return None
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
            return payload["mark"]
        except (ValueError, KeyError, TypeError) as exc:
            raise WatermarkCorruptError(
                f"watermark file {self.path.name} is unreadable; fix or remove it deliberately"
            ) from exc

    def save(self, value: Any) -> None:
        """Atomically replace the stored mark (temp file, fsync, `os.replace`)."""
        self.directory.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.directory, prefix=self.path.name, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump({"mark": value}, handle)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, self.path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    def commit(self, mark: Any) -> None:
        """Advance the mark after the caller's downstream write succeeded."""
        current = self.load()
        if current is not None and mark < current:
            raise WatermarkRegressionError(
                f"refusing to move the watermark back from {current!r} to {mark!r}"
            )
        self.save(mark)


@dataclass(frozen=True)
class IncrementalBatch:
    """What one incremental read produced. Nothing has been committed."""

    frame: pd.DataFrame
    proposed_mark: Any | None
    advanced: bool
    """True when `proposed_mark` is past the stored mark, so a commit would change it."""


def _json_safe(value: Any) -> Any:
    if isinstance(value, pd.Timestamp):
        return value.isoformat()
    if isinstance(value, np.integer):
        return int(value)
    if isinstance(value, np.floating):
        value = float(value)
    if isinstance(value, float) and math.isnan(value):
        raise DataContractError("cursor column maximum is NaN; refusing to propose a mark")
    return value


def read_incremental(
    read_since: Callable[[Any | None], pd.DataFrame],
    cursor_column: str,
    store: WatermarkStore,
    contract: DataContract,
) -> IncrementalBatch:
    """Read rows past the stored mark and check them. Does not save the mark.

    `read_since(mark)` receives the stored mark (None on a first run) and returns rows
    with `cursor > mark`. The schema is checked even for an empty result.
    """
    mark = store.load()
    frame = read_since(mark)
    if cursor_column not in frame.columns:
        raise DataContractError(f"cursor column {cursor_column!r} missing from the result")
    check_frame(frame, contract, allow_empty=True)
    if frame.empty:
        return IncrementalBatch(frame, mark, False)
    if frame[cursor_column].isna().any():
        raise DataContractError(f"cursor column {cursor_column!r} holds nulls or NaN")
    proposed = _json_safe(frame[cursor_column].max())
    if mark is not None and not proposed > mark:
        return IncrementalBatch(frame, mark, False)
    return IncrementalBatch(frame, proposed, True)
