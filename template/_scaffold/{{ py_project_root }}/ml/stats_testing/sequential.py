"""Group-sequential testing: O'Brien-Fleming boundaries, a stopping decision, and an SRM check.

Peeking at a fixed-horizon test inflates the false-positive rate (five looks at 1.96 reject
about 14% of true nulls). O'Brien-Fleming boundaries spend the 5% across the looks so the
overall rate stays at alpha: strict early, near 1.96 at the end.

Not built: repeated confidence intervals, mSPRT, futility stopping. An estimate from a trial
that stopped early is biased away from zero, and its fixed-sample interval under-covers;
`SequentialDecision.stopped_early` exists so a readout can say so.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np


def _no_crossing_prob(c: float, n_looks: int) -> float:
    """P(|Z_k| < c*sqrt(K/k) for every k) under H0, equally spaced information fractions.

    Z_k correlation is sqrt(t_i / t_j) for i <= j, t_k = k / K.
    """
    from scipy.stats import multivariate_normal

    t = np.arange(1, n_looks + 1) / n_looks
    cov = np.sqrt(np.minimum.outer(t, t) / np.maximum.outer(t, t))
    b = c * np.sqrt(n_looks / np.arange(1, n_looks + 1))
    return float(
        multivariate_normal.cdf(b, mean=np.zeros(n_looks), cov=cov, lower_limit=-b)
    )


def obrien_fleming_bounds(n_looks: int, alpha: float = 0.05) -> list[float]:
    """Two-sided critical |z| per look, z_k = c * sqrt(K / k).

    `c` is found by bisection so the exact joint crossing probability under H0 equals alpha.
    Reference value: K=5, alpha=0.05 gives c about 2.04 (final bound 2.04, first bound 4.56).
    """
    if n_looks < 1:
        raise ValueError("n_looks must be >= 1")
    if n_looks == 1:
        from scipy.stats import norm

        return [float(norm.ppf(1 - alpha / 2))]
    lo, hi = 1.5, 4.0  # crossing prob is decreasing in c
    for _ in range(25):
        mid = (lo + hi) / 2
        if 1 - _no_crossing_prob(mid, n_looks) > alpha:
            lo = mid
        else:
            hi = mid
    c = (lo + hi) / 2
    return [float(c * np.sqrt(n_looks / k)) for k in range(1, n_looks + 1)]


@dataclass(frozen=True)
class SequentialDecision:
    decision: str  # "stop" | "continue"
    look: int | None  # 1-indexed look at which the boundary was crossed
    stopped_early: bool  # crossed before the final planned look


def sequential_decision(z_stats: Sequence[float], bounds: Sequence[float]) -> SequentialDecision:
    """First look whose |z| reaches its boundary, else continue."""
    if len(z_stats) > len(bounds):
        raise ValueError(f"{len(z_stats)} looks given but only {len(bounds)} planned")
    for k, (z, b) in enumerate(zip(z_stats, bounds, strict=False), start=1):
        if abs(z) >= b:
            return SequentialDecision("stop", k, k < len(bounds))
    return SequentialDecision("continue", None, False)


@dataclass(frozen=True)
class SrmResult:
    p_value: float
    flagged: bool


def srm_check(
    n_treat: int, n_control: int, expected_ratio: float = 1.0, threshold: float = 0.001
) -> SrmResult:
    """Sample-ratio-mismatch chi-square against the designed treat:control ratio."""
    from scipy.stats import chisquare

    total = n_treat + n_control
    exp_t = total * expected_ratio / (1 + expected_ratio)
    p = float(chisquare([n_treat, n_control], [exp_t, total - exp_t]).pvalue)
    return SrmResult(p_value=p, flagged=p < threshold)
