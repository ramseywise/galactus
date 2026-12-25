"""Errors by slice: where the model is wrong, with the count beside every rate.

A confusion matrix says how often a model errs; it does not say where. This module
cuts the errors at one operating point by the levels of chosen columns (and by score
decile) and prices each slice with the stated costs, so the reader can see which
segment carries the cost.

Three rules keep the table honest:

- A rate is printed with its count, and a slice below `min_count` rows (or with too
  few positives or negatives for a rate to mean anything) is marked `low_count` and
  not ranked: ranking the worst of many thin slices ranks noise.
- A rate with a zero denominator is `None`, never 0.0.
- Everything works on positional numpy arrays. A frame's index is not a row number
  (a filtered frame has gaps), so nothing here aligns on it.

Counts, rates and costs are computed from the arrays, never typed.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pandas as pd

MIN_SLICE_COUNT = 100
"""A planner default, not measured: at a 20% rate n=100 gives a standard error near 4 points."""

MIN_SLICE_CLASS_COUNT = 20
"""A slice needs at least this many positives and this many negatives to be ranked."""

MISSING_LEVEL = "(missing)"
DECILE_COLUMN = "score_decile"


@dataclass(frozen=True)
class SliceRow:
    """One level of one column. A `low_count` row keeps only column, level and `n`."""

    column: str
    level: str
    n: int
    low_count: bool
    n_positive: int | None = None
    flagged: int | None = None
    false_positives: int | None = None
    false_negatives: int | None = None
    fpr: float | None = None
    fnr: float | None = None
    error_rate: float | None = None
    cost: float | None = None
    cost_per_row: float | None = None
    share_of_cost: float | None = None


@dataclass(frozen=True)
class ErrorSliceTable:
    rows: tuple[SliceRow, ...]
    min_count: int
    n_compared: int
    """How many slices were rankable: the number the worst-of-many caveat is about."""
    total_cost: float
    skipped: dict[str, str] = field(default_factory=dict)

    def ranked(self) -> list[SliceRow]:
        """Rankable rows, dearest per row first; ties by size then name."""
        keep = [r for r in self.rows if not r.low_count]
        return sorted(keep, key=lambda r: (-(r.cost_per_row or 0.0), -r.n, r.column, r.level))

    def low_count_rows(self) -> list[SliceRow]:
        return [r for r in self.rows if r.low_count]


def score_deciles(y_prob) -> pd.Series:
    """Score decile labels `d1..dk` (d1 lowest). Ties drop bins: fewer, never an error."""
    scores = pd.Series(np.asarray(y_prob, dtype=float))
    if scores.nunique() <= 1:
        return pd.Series(["d1"] * len(scores), name=DECILE_COLUMN)
    codes = pd.qcut(scores, 10, labels=False, duplicates="drop")
    labels = codes.map(lambda c: f"d{int(c) + 1}")
    return labels.rename(DECILE_COLUMN)


def _levels(values) -> np.ndarray:
    series = pd.Series(np.asarray(values, dtype=object))
    missing = series.isna().to_numpy()
    out = series.astype(str).to_numpy(dtype=object)
    out[missing] = MISSING_LEVEL
    return out


def _rate(num: int, den: int) -> float | None:
    return None if den == 0 else num / den


def error_slice_table(
    y_true,
    flagged,
    frame,
    columns,
    *,
    deciles,
    cost_fp: float,
    cost_fn: float,
    positive_label: Any = 1,
    min_count: int = MIN_SLICE_COUNT,
    max_levels: int = 20,
) -> ErrorSliceTable:
    """Errors at the `flagged` operating point, by level of each column and by score decile.

    `flagged` is one boolean per row, ideally from `out_of_fold_flags`, so no row is
    judged by a cut that saw it. `frame` is the source frame (it may carry columns the
    model never used); rows are matched by position. A column that is absent, has more
    than `max_levels` values, or has one level goes to `skipped` with the reason.
    """
    if cost_fp <= 0 or cost_fn <= 0:
        raise ValueError(f"costs must be positive, got cost_fp={cost_fp}, cost_fn={cost_fn}")
    actual = np.asarray(y_true) == positive_label
    pred = np.asarray(flagged, dtype=bool)
    n_rows = len(actual)
    if len(pred) != n_rows or len(frame) != n_rows:
        raise ValueError(
            f"y_true has {n_rows} rows, flagged {len(pred)}, frame {len(frame)}; they must match"
        )
    decile_values = np.asarray(deciles, dtype=object)
    if len(decile_values) != n_rows:
        raise ValueError(f"deciles has {len(decile_values)} rows, expected {n_rows}")

    fp_all = pred & ~actual
    fn_all = ~pred & actual
    total_cost = float(cost_fp * int(fp_all.sum()) + cost_fn * int(fn_all.sum()))

    rows: list[SliceRow] = []
    skipped: dict[str, str] = {}
    sources: list[tuple[str, np.ndarray]] = []
    for col in columns:
        if col not in frame.columns:
            skipped[col] = "absent"
            continue
        levels = _levels(frame[col].to_numpy())
        n_levels = len(set(levels.tolist()))
        if n_levels <= 1:
            skipped[col] = "one level"
        elif n_levels > max_levels:
            skipped[col] = "too many levels"
        else:
            sources.append((col, levels))
    sources.append((DECILE_COLUMN, _levels(decile_values)))

    for col, levels in sources:
        for level in sorted(set(levels.tolist())):
            mask = levels == level
            n = int(mask.sum())
            n_pos = int((mask & actual).sum())
            n_neg = n - n_pos
            if n < min_count or n_pos < MIN_SLICE_CLASS_COUNT or n_neg < MIN_SLICE_CLASS_COUNT:
                rows.append(SliceRow(column=col, level=level, n=n, low_count=True))
                continue
            fp = int((mask & fp_all).sum())
            fn = int((mask & fn_all).sum())
            cost = float(cost_fp * fp + cost_fn * fn)
            rows.append(
                SliceRow(
                    column=col,
                    level=level,
                    n=n,
                    low_count=False,
                    n_positive=n_pos,
                    flagged=int((mask & pred).sum()),
                    false_positives=fp,
                    false_negatives=fn,
                    fpr=_rate(fp, n_neg),
                    fnr=_rate(fn, n_pos),
                    error_rate=(fp + fn) / n,
                    cost=cost,
                    cost_per_row=cost / n,
                    share_of_cost=_rate_float(cost, total_cost),
                )
            )
    n_compared = sum(1 for r in rows if not r.low_count)
    return ErrorSliceTable(
        rows=tuple(rows),
        min_count=int(min_count),
        n_compared=n_compared,
        total_cost=total_cost,
        skipped=skipped,
    )


def _rate_float(num: float, den: float) -> float | None:
    return None if den == 0 else num / den
