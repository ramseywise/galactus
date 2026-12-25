"""User-clustered bootstrap with failed replicates counted at the worst value.

A replicate resamples users (all their rows, in the training and the evaluation window
together) and refits the propensity table. A replicate that loses support for a cell the
policy relies on (fewer than `min_count` rows, or propensity under `min_prop`) is a failed
replicate: it is not scored, not clipped and not redrawn. Failed replicates are not a
random subset (they come from thin cells, which also carry the largest weights), so
dropping them would trim one tail. Instead, for the lower bound each counts as -inf and
for the upper bound as +inf: the widest interval any value of them could give. A bound
that is not finite makes the interval `NotApplicable`.

The interval covers evaluation sampling and propensity-table error. It does not cover the
variance of learning the policy: the policy is fitted once and held fixed.
"""

from __future__ import annotations

import numpy as np


def user_counts(rng: np.random.Generator, n_users: int) -> np.ndarray:
    """How many times each user is drawn in one resample of `n_users` users with replacement."""
    return np.bincount(rng.integers(0, n_users, size=n_users), minlength=n_users).astype(float)


def interval_with_failures(
    values: np.ndarray, alpha: float = 0.05
) -> tuple[float, float, int]:
    """Percentile interval over all replicates, failed ones (NaN) at -inf low and +inf high.

    Returns (low, high, n_failed). Percentiles use method="lower" for the low bound and
    "higher" for the high bound, so no interpolation between an infinite and a finite value
    happens. A bound that is still infinite or NaN is returned as such; the caller turns
    it into `NotApplicable`.
    """
    v = np.asarray(values, dtype=float)
    failed = np.isnan(v)
    lo_list = np.where(failed, -np.inf, v)
    hi_list = np.where(failed, np.inf, v)
    lo = float(np.percentile(lo_list, 100 * alpha / 2, method="lower"))
    hi = float(np.percentile(hi_list, 100 * (1 - alpha / 2), method="higher"))
    return lo, hi, int(failed.sum())
