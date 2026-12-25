from __future__ import annotations

import math

import numpy as np
import pytest

from ml.stats_testing.power import (
    achieved_power_proportions,
    required_sample_size_proportions,
)
from ml.stats_testing.sequential import (
    obrien_fleming_bounds,
    sequential_decision,
    srm_check,
)

K = 5


def _z_paths(n_runs: int, theta: float, seed: int) -> np.ndarray:
    """Z_k = (theta*t_k + B(t_k)) / sqrt(t_k) at K equally spaced looks."""
    rng = np.random.default_rng(seed)
    dt = 1 / K
    inc = rng.normal(size=(n_runs, K)) * math.sqrt(dt) + theta * dt
    s = inc.cumsum(axis=1)
    t = np.arange(1, K + 1) * dt
    return s / np.sqrt(t)


def test_bounds_constant_matches_reference():
    b = obrien_fleming_bounds(K, 0.05)
    c = b[-1]  # final bound equals c since sqrt(K/K) = 1
    assert abs(c - 2.04) < 0.01
    assert all(b[i] > b[i + 1] for i in range(K - 1))  # strict early, relaxed late


def test_peeking_inflates_obf_holds():
    z = _z_paths(2000, 0.0, seed=11)
    bounds = obrien_fleming_bounds(K, 0.05)
    naive = (np.abs(z) >= 1.96).any(axis=1).mean()
    obf = (np.abs(z) >= np.array(bounds)).any(axis=1).mean()
    assert naive > 0.10
    assert obf <= 0.06


def test_stops_under_true_effect():
    theta = 1.96 + 1.2816  # 90% power at the final look of a fixed-sample test
    z = _z_paths(500, theta, seed=12)
    bounds = obrien_fleming_bounds(K, 0.05)
    stopped = sum(sequential_decision(list(row), bounds).decision == "stop" for row in z)
    assert stopped / 500 >= 0.80


def test_decision_fields_and_overlong_input():
    bounds = [4.0, 3.0, 2.0]
    d = sequential_decision([1.0, 3.5], bounds)
    assert (d.decision, d.look, d.stopped_early) == ("stop", 2, True)
    d = sequential_decision([1.0, 1.0, 2.5], bounds)
    assert (d.decision, d.look, d.stopped_early) == ("stop", 3, False)
    assert sequential_decision([1.0], bounds).decision == "continue"
    with pytest.raises(ValueError):
        sequential_decision([0.0] * 4, bounds)


def test_srm_flags_55_45_split():
    assert srm_check(11_000, 9_000).flagged
    assert not srm_check(10_020, 9_980).flagged


def test_proportion_sample_size_matches_closed_form():
    from scipy.stats import norm

    p0, p1 = 0.10, 0.12
    z = norm.ppf(0.975) + norm.ppf(0.80)
    closed = z**2 * (p0 * (1 - p0) + p1 * (1 - p1)) / (p1 - p0) ** 2
    n = required_sample_size_proportions(p0, p1, 0.05, 0.80)
    assert abs(n - closed) / closed < 0.01
    assert abs(achieved_power_proportions(n, p0, p1) - 0.80) < 0.01
