"""Agreement statistics between two binary raters (a judge and a human label).

Pure stdlib; imports nothing else in the eval tree. Ported from the formulas in
``runs/ai/knowledge-graph/src/kg/judge/calibration.py`` (statistics only).

The kappa interval is the Wilson interval on observed agreement mapped through
``(p - p_e) / (1 - p_e)`` with chance agreement ``p_e`` held fixed. It ignores the
sampling variance of ``p_e``, so it is slightly narrower than a large-sample kappa
interval. It is clipped to [-1, 1].
"""

from __future__ import annotations

import math
from dataclasses import dataclass

Z95 = 1.96


def wilson(successes: int, n: int, z: float = Z95) -> tuple[float, float] | None:
    """Wilson score interval for a binomial proportion; None when n == 0."""
    if n == 0:
        return None
    p = successes / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return max(0.0, centre - half), min(1.0, centre + half)


@dataclass(frozen=True)
class Agreement:
    """Judge-vs-reference agreement. Pairs are (reference, judge); True = positive."""

    n: int
    observed: float
    observed_ci: tuple[float, float]
    kappa: float | None
    kappa_ci: tuple[float, float] | None
    tpr: float | None
    tnr: float | None


def agreement(pairs: list[tuple[bool, bool]]) -> Agreement | None:
    """Agreement of the second rater with the first; None when there are no pairs.

    ``kappa`` and ``kappa_ci`` are None when chance agreement is 1 (one class on both sides).
    ``tpr`` is judge-positive among reference-positive, ``tnr`` judge-negative among
    reference-negative; each is None when its denominator is 0.
    """
    n = len(pairs)
    if n == 0:
        return None
    tp = sum(1 for r, j in pairs if r and j)
    fn = sum(1 for r, j in pairs if r and not j)
    fp = sum(1 for r, j in pairs if not r and j)
    tn = sum(1 for r, j in pairs if not r and not j)
    agree = tp + tn
    ci = wilson(agree, n)
    assert ci is not None
    p_e = ((tp + fn) * (tp + fp) + (tn + fp) * (tn + fn)) / (n * n)
    kappa: float | None = None
    kappa_ci: tuple[float, float] | None = None
    if p_e < 1.0:

        def to_kappa(p: float) -> float:
            return max(-1.0, min(1.0, (p - p_e) / (1 - p_e)))

        kappa = to_kappa(agree / n)
        kappa_ci = (to_kappa(ci[0]), to_kappa(ci[1]))
    return Agreement(
        n=n,
        observed=agree / n,
        observed_ci=ci,
        kappa=kappa,
        kappa_ci=kappa_ci,
        tpr=tp / (tp + fn) if tp + fn else None,
        tnr=tn / (tn + fp) if tn + fp else None,
    )
