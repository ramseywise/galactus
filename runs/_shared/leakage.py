"""The single-feature leakage scan, shared by every classification run.

Toolkit-free: pandas + scikit-learn only, no `ml` or `experiments` import. It started in
`runs/ml/lending/src/guards.py`; fraud and credit reported ROC-AUC with no scan on the
frame, so it moved here and all three call the same function.
"""

from __future__ import annotations

import pandas as pd
from sklearn.metrics import roc_auc_score


class GuardError(SystemExit):
    """Abort, not warn — a warning in a long log is silent failure."""


def single_feature_auc_alarm(
    df: pd.DataFrame,
    target: str,
    threshold: float = 0.95,
    allowlist: tuple[str, ...] = (),
) -> None:
    """A single column that nearly separates the label is a leak.

    Two passes. First, per-column ROC-AUC over rank-comparable (numeric, non-constant)
    columns, scored on the rows where the column is present. Second, for every column of
    any type, ROC-AUC of *whether the value is missing*: a field filled in only after the
    outcome separates the label by its gaps, which the first pass drops before scoring.

    The allowlist names columns, and exempts a column from both passes. A column
    over `threshold` that is not allowlisted aborts — the allowlist friction is the
    feature: overriding the alarm requires naming the column and arguing it in review.
    """
    y = df[target]
    offenders = []
    numeric = df.select_dtypes(include="number").drop(
        columns=[c for c in (target,) if c in df.columns], errors="ignore"
    )
    for col in numeric.columns:
        series = numeric[col]
        mask = series.notna()
        # AUC needs both classes and at least two distinct values to rank.
        if mask.sum() == 0 or y[mask].nunique() < 2 or series[mask].nunique() < 2:
            continue
        auc = roc_auc_score(y[mask], series[mask])
        # Direction-free: a perfect *negative* ranker separates just as well.
        auc = max(auc, 1.0 - auc)
        if auc >= threshold and col not in allowlist:
            offenders.append((col, round(float(auc), 4)))
    for col in df.columns.drop(target):
        missing = df[col].isna()
        if missing.all() or not missing.any() or y.nunique() < 2 or col in allowlist:
            continue
        auc = roc_auc_score(y, missing.astype(int))
        auc = max(auc, 1.0 - auc)
        if auc >= threshold:
            offenders.append((f"{col} (missingness)", round(float(auc), 4)))
    if offenders:
        raise GuardError(
            f"single-feature AUC alarm (threshold {threshold}): {offenders}. "
            "A lone near-perfect predictor is post-outcome information until argued "
            "otherwise; allowlist it explicitly if it is genuinely legitimate."
        )
