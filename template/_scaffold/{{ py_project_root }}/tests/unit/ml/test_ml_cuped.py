from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from ml.causal.guards import PostTreatmentCovariateError, UndeclaredCovariateTimingError
from ml.stats_testing.cuped import cuped_adjust

TIMING = {"x_pre": "pre"}


def _arm(n: int, rho: float, effect: float, seed: int):
    rng = np.random.default_rng(seed)
    x = rng.normal(size=n)
    treat = rng.integers(0, 2, size=n)
    y = rho * x + np.sqrt(1 - rho**2) * rng.normal(size=n) + effect * treat
    return y, pd.DataFrame({"x_pre": x}), treat


def test_cuped_recovers_effect_and_variance_cut():
    y, x, t = _arm(40_000, 0.70, 0.12, seed=1)
    res = cuped_adjust(y, x, t, TIMING)
    assert abs(res.effect - 0.12) < 0.03
    assert abs(res.variance_reduction - 0.49) < 0.05
    assert res.se < res.naive_se
    assert res.ci_low < 0.12 < res.ci_high


def test_cuped_ci_coverage():
    hits = 0
    for seed in range(300):
        y, x, t = _arm(1_500, 0.70, 0.12, seed=1000 + seed)
        r = cuped_adjust(y, x, t, TIMING)
        hits += r.ci_low <= 0.12 <= r.ci_high
    assert 0.92 <= hits / 300 <= 0.98


def test_post_treatment_covariate_rejected():
    y, x, t = _arm(500, 0.5, 0.1, seed=2)
    with pytest.raises(PostTreatmentCovariateError):
        cuped_adjust(y, x, t, {"x_pre": "post"})


def test_undeclared_timing_rejected():
    y, x, t = _arm(500, 0.5, 0.1, seed=2)
    with pytest.raises(UndeclaredCovariateTimingError):
        cuped_adjust(y, x, t, {})
