"""IPW and matching against synthetic data with a known effect (ATE = ATT = 0.30)."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from ml.causal.guards import PostTreatmentCovariateError, UndeclaredCovariateTimingError
from ml.causal.result import UNMEASURED_CONFOUNDING
from ml.causal.weighting import (
    RULE_ESS,
    RULE_MATCH,
    RULE_OVERLAP,
    RULE_SMD,
    RULE_WEIGHT,
    OverlapReport,
    _fit_logit,
    adjust_effect,
    balance_table,
    estimate_propensity,
    evaluate_checks,
    ipw_ate,
    naive_difference,
)

TRUE = 0.30
TIMING = {"x1": "pre", "x2": "pre"}
COLS = ["x1", "x2"]


def _frame(n, seed, a1=0.8, a2=0.5, intercept=0.0, nonlinear=False):
    rng = np.random.default_rng(seed)
    x1, x2 = rng.normal(size=n), rng.normal(size=n)
    if nonlinear:
        logit = 1.2 * x1**2 - 1.2 + 0.5 * x2
        y0 = 0.8 * x1**2 + 0.4 * x2
    else:
        logit = intercept + a1 * x1 + a2 * x2
        y0 = 0.8 * x1 + 0.4 * x2
    t = (rng.uniform(size=n) < 1 / (1 + np.exp(-logit))).astype(int)
    y = TRUE * t + y0 + rng.normal(size=n)
    return pd.DataFrame({"x1": x1, "x2": x2, "t": t, "y": y})


def _mandated(n, seed, share=0.06):
    """Normal opt-in plus a mandated group (treated with certainty): no comparable control."""
    df = _frame(n, seed, a1=0.6, a2=0.0, intercept=-1.9)
    rng = np.random.default_rng(seed + 1)
    g = (rng.uniform(size=n) < share).astype(int)
    df["g"] = g
    df.loc[df.g == 1, "t"] = 1
    df["y"] = TRUE * df.t + 0.8 * df.x1 + rng.normal(size=n)
    return df


def test_logit_matches_statsmodels():
    import statsmodels.api as sm

    df = _frame(3000, 1)
    ref = sm.Logit(df.t, sm.add_constant(df[COLS])).fit(disp=0).predict(sm.add_constant(df[COLS]))
    mine = 1 / (1 + np.exp(-_fit_logit(df[COLS].to_numpy(), df.t.to_numpy(float))))
    assert np.abs(ref.to_numpy() - mine).max() < 1e-6


def test_ipw_beats_naive_baseline():
    df = _frame(20_000, 3)
    naive = naive_difference(df, "t", "y")
    res = adjust_effect(df, "t", "y", COLS, TIMING, "ipw", n_boot=100)
    print(f"MEASURED naive_bias={naive - TRUE:.4f} ipw_bias={res.effect - TRUE:.4f}")
    assert res.abstain is None and res.estimand == "ATE"
    assert abs(naive - TRUE) > 0.15
    assert abs(res.effect - TRUE) < 0.05
    assert abs(res.effect - TRUE) < abs(naive - TRUE)
    assert res.ci[0] < TRUE < res.ci[1]
    assert UNMEASURED_CONFOUNDING in res.assumptions
    assert all(res.checks.values())


def test_matching_recovers_att():
    df = _frame(20_000, 4)
    res = adjust_effect(df, "t", "y", COLS, TIMING, "match", n_boot=60)
    print(f"MEASURED match_bias={res.effect - TRUE:.4f}")
    assert res.abstain is None and res.estimand == "ATT"
    assert abs(res.effect - TRUE) < 0.07
    assert UNMEASURED_CONFOUNDING in res.assumptions


def test_ipw_ci_coverage():
    hits = 0
    for seed in range(300):
        df = _frame(1_500, 5000 + seed)
        _, (lo, hi), _ = ipw_ate(df, "t", "y", COLS, TIMING, n_boot=200, seed=seed)
        hits += lo <= TRUE <= hi
    print(f"MEASURED ipw_coverage={hits / 300:.3f}")
    assert 0.92 <= hits / 300 <= 0.98


def test_balance_table_includes_squares_and_improves():
    df = _frame(10_000, 6)
    from ml.causal.weighting import ipw_weights

    ps = estimate_propensity(df, "t", COLS, TIMING)
    tab = balance_table(df, "t", COLS, ipw_weights(ps, df.t.to_numpy()))
    assert {"x1", "x1^2", "x2", "x2^2"} <= set(tab.index)
    assert tab.loc["x1", "smd_after"] ** 2 < tab.loc["x1", "smd_before"] ** 2


def _only(res, rule):
    assert res.abstain == rule, res.abstain
    assert res.effect is None and res.ci is None
    assert {r for r, ok in res.checks.items() if not ok} == {rule}, res.checks


def test_non_overlap_abstains_on_overlap_only():
    df = _frame(20_000, 7, a1=1.9, a2=0.6)
    res = adjust_effect(df, "t", "y", COLS, TIMING, "ipw")
    print("MEASURED nonoverlap checks", res.checks, res.details["overlap"])
    _only(res, RULE_OVERLAP)


def test_dropped_treated_abstains_on_matching_only():
    df = _mandated(20_000, 8)
    res = adjust_effect(df, "t", "y", ["x1", "g"], {"x1": "pre", "g": "pre"}, "match")
    print("MEASURED mandated checks", res.checks, res.details["overlap"])
    _only(res, RULE_MATCH)


def test_each_rule_fires_alone_at_function_level():
    ok = OverlapReport(0.1, 0.9, 0.0, 90, 90, 100, 100, 0.01)
    assert all(evaluate_checks(0.05, ok).values())
    assert [r for r, v in evaluate_checks(0.2, ok).items() if not v] == [RULE_SMD]
    bad = OverlapReport(0.1, 0.9, 0.2, 90, 90, 100, 100, 0.01)
    assert [r for r, v in evaluate_checks(0.05, bad).items() if not v] == [RULE_OVERLAP]
    bad = OverlapReport(0.1, 0.9, 0.0, 20, 90, 100, 100, 0.01)
    assert [r for r, v in evaluate_checks(0.05, bad).items() if not v] == [RULE_ESS]
    bad = OverlapReport(0.1, 0.9, 0.0, 90, 90, 100, 100, 0.15)
    assert [r for r, v in evaluate_checks(0.05, bad).items() if not v] == [RULE_WEIGHT]
    assert [r for r, v in evaluate_checks(0.05, ok, 0.7).items() if not v] == [RULE_MATCH]
    assert not evaluate_checks(float("nan"), ok)[RULE_SMD]


def test_misspecified_propensity_is_caught_or_accurate():
    df = _frame(20_000, 9, nonlinear=True)
    res = adjust_effect(df, "t", "y", COLS, TIMING, "ipw", n_boot=50)
    print("MEASURED nonlinear", res.abstain, res.effect, res.details["max_smd_after"])
    if res.abstain is None:
        assert abs(res.effect - TRUE) < 0.05
    else:
        assert res.abstain == RULE_SMD


def test_post_treatment_and_undeclared_covariates_raise():
    df = _frame(500, 10)
    df["mediator"] = df.t + df.x1
    with pytest.raises(PostTreatmentCovariateError):
        adjust_effect(df, "t", "y", ["x1", "mediator"], {"x1": "pre", "mediator": "post"})
    with pytest.raises(UndeclaredCovariateTimingError):
        estimate_propensity(df, "t", ["x1", "mediator"], {"x1": "pre"})
    with pytest.raises(PostTreatmentCovariateError):
        ipw_ate(df, "t", "y", ["mediator"], {"mediator": "post"})


def test_match_weights_with_an_empty_arm_abstains_instead_of_raising():
    from ml.causal.weighting import _match_weights

    ps = np.full(6, 0.5)
    for arm in (0, 1):
        w, share = _match_weights(ps, np.full(6, arm))
        assert share == 0.0
        assert not w.any()


def test_ipw_bootstrap_with_empty_arm_resamples_reports_no_ci_not_zerodivision():
    df = _frame(12, 0)
    df["t"] = [1] + [0] * 11  # a resample misses the lone treated unit about a third of the time
    _eff, ci, se = ipw_ate(df, "t", "y", COLS, TIMING, n_boot=60, seed=1)
    assert np.isnan(se)
    assert np.isnan(ci[0]) and np.isnan(ci[1])
