"""CUPED variance reduction for a randomised experiment.

Controlled-experiment Using Pre-Experiment Data: subtract the part of the outcome that a
pre-assignment covariate predicts, y_adj = y - theta * (x - mean(x)), theta = cov(x, y) /
var(x). Because x was measured before assignment it is independent of treatment, so the
adjusted difference in means is still unbiased and its variance falls by about rho^2.

The covariate-timing rule is enforced, not documented: the caller declares every column
`pre` or `post` and `check_pre_treatment` refuses anything else.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

import numpy as np
import pandas as pd

from ml.causal.guards import Timing, check_pre_treatment


@dataclass(frozen=True)
class CupedResult:
    effect: float
    ci_low: float
    ci_high: float
    se: float
    theta: tuple[float, ...]
    variance_reduction: float  # 1 - var(y_adj) / var(y); about rho^2
    naive_effect: float
    naive_se: float


def cuped_adjust(
    y: np.ndarray,
    x_pre: pd.DataFrame,
    treat: np.ndarray,
    timing: Mapping[str, Timing],
    alpha: float = 0.05,
) -> CupedResult:
    """CUPED-adjusted difference in means (treated minus control) with a normal CI."""
    from scipy.stats import norm

    cols = check_pre_treatment(list(x_pre.columns), timing)
    y = np.asarray(y, dtype=float)
    t = np.asarray(treat).astype(bool)
    x = x_pre[cols].to_numpy(dtype=float)
    xc = x - x.mean(axis=0)
    yc = y - y.mean()
    theta, *_ = np.linalg.lstsq(xc, yc, rcond=None)
    y_adj = y - xc @ theta

    def diff(v: np.ndarray) -> tuple[float, float]:
        a, b = v[t], v[~t]
        return float(a.mean() - b.mean()), float(
            np.sqrt(a.var(ddof=1) / len(a) + b.var(ddof=1) / len(b))
        )

    effect, se = diff(y_adj)
    naive, naive_se = diff(y)
    z = float(norm.ppf(1 - alpha / 2))
    return CupedResult(
        effect=effect,
        ci_low=effect - z * se,
        ci_high=effect + z * se,
        se=se,
        theta=tuple(float(v) for v in theta),
        variance_reduction=float(1 - y_adj.var() / y.var()),
        naive_effect=naive,
        naive_se=naive_se,
    )
