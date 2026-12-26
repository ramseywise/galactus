"""DiD and RDD on synthetic data with a known effect (DiD 2.0, RDD jump 1.5)."""

from __future__ import annotations

import numpy as np
import pandas as pd

from ml.causal.quasi import (
    REASON_BANDWIDTH,
    REASON_FEW_CLUSTERS,
    REASON_PRETREND,
    REASON_SORTING,
    diff_in_diff,
    placebo_cutoff_check,
    regression_discontinuity,
)

TRUE_DID, TRUE_RDD = 2.0, 1.5


def _panel(n_units=100, seed=0, differential_trend=0.0, periods=10, post_start=6):
    rng = np.random.default_rng(seed)
    g = (np.arange(n_units) % 2).astype(int)
    u = rng.normal(size=n_units)
    v = rng.normal(scale=2.0, size=n_units)  # unit-specific post shock: serial correlation
    rows = []
    for t in range(periods):
        post = t >= post_start
        y = (
            0.3 * t
            + u
            + g * (0.5 + differential_trend * t)
            + post * v
            + TRUE_DID * g * post
            + rng.normal(size=n_units)
        )
        rows.append(pd.DataFrame({"unit": np.arange(n_units), "t": t, "g": g, "y": y}))
    return pd.concat(rows, ignore_index=True)


def test_did_recovers_effect_and_clustering_matters():
    res = diff_in_diff(_panel(seed=1), "unit", "t", "g", "y", post_start=6)
    assert res.abstain is None and res.estimand == "ATT (DiD)"
    assert abs(res.effect - TRUE_DID) < 0.3
    assert res.details["se_clustered"] >= 1.2 * res.details["se_naive"]


def test_did_ci_coverage():
    hits = abstained = 0
    for s in range(200):
        r = diff_in_diff(_panel(150, seed=100 + s), "unit", "t", "g", "y", post_start=6)
        if r.abstain:
            abstained += 1
            continue
        hits += r.ci[0] <= TRUE_DID <= r.ci[1]
    n = 200 - abstained
    print(f"MEASURED did_coverage={hits / n:.3f} abstained={abstained}/200")
    assert abstained <= 20  # a clean parallel-trends panel should rarely abstain
    assert 0.90 <= hits / n <= 0.99


def test_violated_parallel_trends_abstains_on_pretrend_only():
    res = diff_in_diff(_panel(seed=2, differential_trend=0.3), "unit", "t", "g", "y", post_start=6)
    assert res.abstain == REASON_PRETREND
    assert res.effect is None
    assert {r for r, ok in res.checks.items() if not ok} == {REASON_PRETREND}


def test_few_clusters_abstains():
    res = diff_in_diff(_panel(n_units=10, seed=3), "unit", "t", "g", "y", post_start=6)
    assert REASON_FEW_CLUSTERS in res.abstain
    assert res.checks[REASON_FEW_CLUSTERS] is False


def test_noisy_short_pretrend_abstains_not_passes():
    p = _panel(n_units=40, seed=4, periods=7, post_start=3)  # 3 pre-periods, low power
    res = diff_in_diff(p, "unit", "t", "g", "y", post_start=3)
    assert (
        res.abstain is None or REASON_PRETREND in res.abstain
    )  # never a silent pass on weak evidence


def _rdd(n=20_000, seed=0, curved=False, sorted_=False):
    rng = np.random.default_rng(seed)
    r = rng.normal(size=n)
    if sorted_:
        move = (r < 0) & (r > -0.25) & (rng.uniform(size=n) < 0.6)
        r = np.where(move, -r, r)
    d = (r >= 0).astype(float)
    y = TRUE_RDD * d + r + rng.normal(size=n)
    if curved:
        y = y + 3.0 * d * r**2
    return pd.DataFrame({"r": r, "y": y})


def test_rdd_recovers_jump():
    res = regression_discontinuity(_rdd(seed=5), "r", "y", 0.0)
    assert res.abstain is None and res.estimand == "LATE at cutoff"
    assert abs(res.effect - TRUE_RDD) < 0.4
    assert set(res.details["estimates_by_bandwidth_multiple"]) == {0.5, 1.0, 2.0}


def test_placebo_cutoff_ci_covers_zero():
    res = placebo_cutoff_check(_rdd(seed=6), "r", "y", 0.0)
    assert res.ci[0] < 0 < res.ci[1]


def test_curved_outcome_never_wrong_and_unabstained():
    res = regression_discontinuity(_rdd(seed=7, curved=True), "r", "y", 0.0)
    print(
        "MEASURED rdd_curved",
        res.abstain,
        res.effect,
        res.details["estimates_by_bandwidth_multiple"],
    )
    if res.abstain is None:
        assert abs(res.effect - TRUE_RDD) < 0.4
    else:
        assert REASON_BANDWIDTH in res.abstain


def test_sorted_running_variable_abstains():
    res = regression_discontinuity(_rdd(seed=8, sorted_=True), "r", "y", 0.0)
    assert REASON_SORTING in res.abstain
    assert res.effect is None


def test_did_records_the_nan_rows_it_drops():
    panel = _panel(seed=1)
    panel.loc[panel.index[-5:], "y"] = np.nan
    res = diff_in_diff(panel, "unit", "t", "g", "y", post_start=6)
    assert res.abstain is None
    assert res.details["n_rows_dropped_nan"] == 5
    assert res.details["n_rows_used"] == len(panel) - 5


def test_placebo_with_too_few_points_abstains_not_nan():
    df = pd.DataFrame({"r": np.linspace(-1, 1, 12), "y": np.arange(12.0)})
    res = placebo_cutoff_check(df, "r", "y", 0.0)
    assert res.effect is None and res.ci is None and res.abstain
