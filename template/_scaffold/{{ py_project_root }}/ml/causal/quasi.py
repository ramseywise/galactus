"""Quasi-experimental estimators: two-group difference-in-differences and a sharp RDD.

Neither design proves its identifying assumption. Parallel trends cannot be tested after
treatment; the pre-period check here is *evidence* that is required to be tight (an
equivalence test), so a noisy, low-power pre-trend abstains instead of passing. For the RDD,
the smoothness and no-sorting assumptions are probed (bandwidth stability, density at the
cutoff) and never certified. Not built: synthetic control, instrumental variables.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from ml.causal.result import CausalResult

MIN_CLUSTERS = 20
PRETREND_BOUND_SD = 0.10  # 90% CI of the pre-trend slope must lie within +/- this * outcome sd
MIN_PRE_PERIODS = 3
RDD_BANDWIDTH_SD = 0.5
RDD_SPREAD_MAX = 0.4
RDD_DENSITY_RANGE = (0.67, 1.5)

REASON_FEW_CLUSTERS = f"too few clusters (<{MIN_CLUSTERS})"
REASON_PRETREND = "pre-trend not shown to be flat (90% CI of slope outside equivalence bound)"
REASON_BANDWIDTH = "bandwidth-unstable"
REASON_SORTING = "possible sorting at cutoff"
REASON_PLACEBO_THIN = "too few observations around the placebo cutoff"


def pre_trend_test(
    panel: pd.DataFrame, unit: str, time: str, treat: str, outcome: str, post_start: float
) -> dict:
    """Equivalence check on the treated x time slope over pre-periods (cluster-robust).

    Passes only when the 90% CI of the slope lies inside +/- PRETREND_BOUND_SD pre-period
    outcome sds per period.
    """
    import statsmodels.formula.api as smf

    pre = panel[panel[time] < post_start]
    if pre[time].nunique() < MIN_PRE_PERIODS:
        return {"passes": False, "reason": f"fewer than {MIN_PRE_PERIODS} pre-periods"}
    d = pre.assign(
        _t=pre[time].astype(float), _g=pre[treat].astype(float), _y=pre[outcome].astype(float)
    )
    fit = smf.ols("_y ~ _g + _t + _g:_t", data=d).fit(
        cov_type="cluster", cov_kwds={"groups": d[unit]}, use_t=True
    )
    lo, hi = fit.conf_int(alpha=0.10).loc["_g:_t"]
    bound = PRETREND_BOUND_SD * float(d["_y"].std())
    return {
        "passes": bool(-bound <= lo and hi <= bound),
        "slope": float(fit.params["_g:_t"]),
        "ci90": (float(lo), float(hi)),
        "bound": bound,
    }


def diff_in_diff(
    panel: pd.DataFrame,
    unit: str,
    time: str,
    treat: str,
    outcome: str,
    post_start: float,
    cluster: str | None = None,
) -> CausalResult:
    """Two-group, two-period-block DiD with cluster-robust SE. `treat` is the unit-level
    treated-group flag (constant over time); periods >= `post_start` are post."""
    import statsmodels.formula.api as smf

    cluster = cluster or unit
    assumptions = (
        "parallel trends in the absence of treatment: untestable after treatment; "
        "the pre-trend check is evidence only",
        "no spillover between treated and comparison units (SUTVA)",
    )
    n_clusters = int(panel[cluster].nunique())
    pre = pre_trend_test(panel, unit, time, treat, outcome, post_start)
    checks = {REASON_FEW_CLUSTERS: n_clusters >= MIN_CLUSTERS, REASON_PRETREND: pre["passes"]}
    failed = [r for r, ok in checks.items() if not ok]
    details = {"n_clusters": n_clusters, "pre_trend": pre}
    if failed:
        return CausalResult(
            "did", "ATT (DiD)", None, None, "; ".join(failed), assumptions, checks, details
        )
    d = panel.assign(
        _post=(panel[time] >= post_start).astype(float),
        _g=panel[treat].astype(float),
        _y=panel[outcome].astype(float),
    )
    # statsmodels would drop NaN rows silently; drop them here and say how many.
    model_cols = ["_y", "_g", "_post", cluster]
    n_before = len(d)
    d = d.dropna(subset=model_cols)
    details["n_rows_dropped_nan"] = n_before - len(d)
    details["n_rows_used"] = len(d)
    formula = "_y ~ _g + _post + _g:_post"
    clustered = smf.ols(formula, data=d).fit(
        cov_type="cluster", cov_kwds={"groups": d[cluster]}, use_t=True
    )
    naive = smf.ols(formula, data=d).fit()
    lo, hi = clustered.conf_int().loc["_g:_post"]
    details["se_clustered"] = float(clustered.bse["_g:_post"])
    details["se_naive"] = float(naive.bse["_g:_post"])
    return CausalResult(
        "did",
        "ATT (DiD)",
        float(clustered.params["_g:_post"]),
        (float(lo), float(hi)),
        None,
        assumptions,
        checks,
        details,
    )


def _local_linear(r: np.ndarray, y: np.ndarray, cutoff: float, h: float):
    """Jump at `cutoff`: WLS of y on [1, d, r, d*r], triangular kernel, HC1 SE."""
    import statsmodels.api as sm

    x = r - cutoff
    w = np.clip(1 - np.abs(x) / h, 0, None)
    keep = w > 0
    x, y, w = x[keep], y[keep], w[keep]
    d = (x >= 0).astype(float)
    if d.sum() < 10 or (1 - d).sum() < 10:
        return float("nan"), float("nan"), int(keep.sum())
    design = np.column_stack([np.ones_like(x), d, x, d * x])
    fit = sm.WLS(y, design, weights=w).fit(cov_type="HC1")
    return float(fit.params[1]), float(fit.bse[1]), int(keep.sum())


def regression_discontinuity(
    df: pd.DataFrame,
    running: str,
    outcome: str,
    cutoff: float,
    bandwidth: float | None = None,
) -> CausalResult:
    """Sharp RDD, local linear, triangular kernel.

    Bandwidth defaults to RDD_BANDWIDTH_SD x sd(running); the estimate is also taken at
    0.5x and 2x that bandwidth and the result abstains if the three spread by more than
    RDD_SPREAD_MAX. A binned density check at the cutoff flags sorting.
    """
    r = df[running].to_numpy(float)
    y = df[outcome].to_numpy(float)
    h = bandwidth or RDD_BANDWIDTH_SD * float(r.std())
    ests = {m: _local_linear(r, y, cutoff, h * m) for m in (0.5, 1.0, 2.0)}
    vals = [e[0] for e in ests.values()]
    spread = float(np.nanmax(vals) - np.nanmin(vals)) if not np.isnan(vals).any() else float("inf")
    width = 0.5 * h
    left = int(((r >= cutoff - width) & (r < cutoff)).sum())
    right = int(((r >= cutoff) & (r < cutoff + width)).sum())
    ratio = left / right if right else float("inf")
    checks = {
        REASON_BANDWIDTH: spread <= RDD_SPREAD_MAX,
        REASON_SORTING: RDD_DENSITY_RANGE[0] <= ratio <= RDD_DENSITY_RANGE[1],
    }
    failed = [k for k, ok in checks.items() if not ok]
    details = {
        "bandwidth": h,
        "estimates_by_bandwidth_multiple": {m: e[0] for m, e in ests.items()},
        "spread": spread,
        "density_ratio": ratio,
    }
    assumptions = (
        "potential outcomes continuous at the cutoff: not testable",
        "units cannot precisely control their running variable: density check is evidence only",
    )
    if failed:
        return CausalResult(
            "rdd", "LATE at cutoff", None, None, "; ".join(failed), assumptions, checks, details
        )
    est, se, n_eff = ests[1.0]
    details["n_in_window"] = n_eff
    return CausalResult(
        "rdd",
        "LATE at cutoff",
        est,
        (est - 1.96 * se, est + 1.96 * se),
        None,
        assumptions,
        checks,
        details,
    )


def placebo_cutoff_check(
    df: pd.DataFrame, running: str, outcome: str, cutoff: float, bandwidth: float | None = None
) -> CausalResult:
    """RDD at a fake cutoff (median of the running variable below the true one), using only
    data below the real cutoff. A real design should find a jump of zero there."""
    sub = df[df[running] < cutoff]
    fake = float(sub[running].median())
    h = bandwidth or RDD_BANDWIDTH_SD * float(df[running].std())
    est, se, n = _local_linear(sub[running].to_numpy(float), sub[outcome].to_numpy(float), fake, h)
    if np.isnan(est) or np.isnan(se):
        return CausalResult(
            "rdd-placebo",
            "LATE at cutoff",
            None,
            None,
            REASON_PLACEBO_THIN,
            (),
            {REASON_PLACEBO_THIN: False},
            {"fake_cutoff": fake, "n_in_window": n},
        )
    return CausalResult(
        "rdd-placebo",
        "LATE at cutoff",
        est,
        (est - 1.96 * se, est + 1.96 * se),
        None,
        (),
        {},
        {"fake_cutoff": fake, "n_in_window": n},
    )
