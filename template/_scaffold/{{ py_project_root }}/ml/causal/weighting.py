"""Propensity-score weighting and matching for an observational (opt-in) treatment.

The propensity here is P(treated | pre-treatment covariates): a *treatment* propensity.
It is not the logging-policy propensity in `ml/policy/propensity.py`, which is the
probability a bandit's logged policy took an action and serves off-policy evaluation. The
two are different estimands; nothing here imports from `ml/policy`.

What the diagnostics can and cannot see. They see imbalance on the declared covariates
(and their squares), poor overlap, collapsed effective sample size, one unit dominating the
weights, and treated units with no comparable control. They cannot see an unmeasured
confounder, so every result carries that assumption in plain words and never calls the
covariates "balanced" as a verdict.

The logit is a small Newton (IRLS) fit rather than a statsmodels call because the bootstrap
refits it in every replicate; `test_causal_weighting.py` pins it to statsmodels' Logit.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import numpy as np
import pandas as pd

from ml.causal.guards import Timing, check_pre_treatment
from ml.causal.result import UNMEASURED_CONFOUNDING, CausalResult

# Frozen thresholds (plan amendments B6; set before any run).
MAX_SMD_AFTER = 0.10
MAX_OUTSIDE_SHARE = 0.10
PS_BAND = (0.05, 0.95)
MIN_ESS_FRACTION = 0.25
MAX_WEIGHT_SHARE = 0.10
MIN_MATCHED_TREATED_SHARE = 0.80
CALIPER_SD = 0.2
MIN_BOOT_SUCCESS = 0.80  # bootstrap replicates that must yield an estimate before a CI is reported

RULE_SMD = f"max SMD after adjustment > {MAX_SMD_AFTER}"
RULE_OVERLAP = (
    f"poor overlap: >{MAX_OUTSIDE_SHARE:.0%} of units outside [{PS_BAND[0]}, {PS_BAND[1]}]"
)
RULE_ESS = f"effective n < {MIN_ESS_FRACTION:.0%} of arm size"
RULE_WEIGHT = f"extreme weight: one unit holds > {MAX_WEIGHT_SHARE:.0%} of total weight"
RULE_MATCH = "matching dropped >20% of treated"
RULE_BOOT = f"bootstrap unstable: <{MIN_BOOT_SUCCESS:.0%} of replicates had both arms"


def _sigmoid(z: np.ndarray) -> np.ndarray:
    return 1.0 / (1.0 + np.exp(-np.clip(z, -40, 40)))


def _fit_logit(x: np.ndarray, t: np.ndarray, iters: int = 50) -> np.ndarray:
    """Maximum-likelihood logit by Newton steps; returns the linear predictor for `x`."""
    mu, sd = x.mean(axis=0), x.std(axis=0)
    sd[sd == 0] = 1.0
    design = np.column_stack([np.ones(len(x)), (x - mu) / sd])
    beta = np.zeros(design.shape[1])
    ridge = 1e-8 * np.eye(design.shape[1])
    for _ in range(iters):
        p = _sigmoid(design @ beta)
        w = np.clip(p * (1 - p), 1e-10, None)
        step = np.linalg.solve(design.T @ (design * w[:, None]) + ridge, design.T @ (t - p))
        beta += step
        if np.max(np.abs(step)) < 1e-9:
            break
    return design @ beta


def estimate_propensity(
    df: pd.DataFrame,
    treat: str,
    covariates: Sequence[str],
    timing: Mapping[str, Timing],
    clip: tuple[float, float] = (0.01, 0.99),
) -> np.ndarray:
    """Treatment propensity P(T=1 | covariates), clipped. Linear in the covariates."""
    cols = check_pre_treatment(covariates, timing)
    ps = _sigmoid(_fit_logit(df[cols].to_numpy(float), df[treat].to_numpy(float)))
    return np.clip(ps, *clip)


def naive_difference(df: pd.DataFrame, treat: str, outcome: str) -> float:
    """The baseline: treated mean minus control mean, no adjustment."""
    t = df[treat].to_numpy().astype(bool)
    y = df[outcome].to_numpy(float)
    return float(y[t].mean() - y[~t].mean())


def ipw_weights(ps: np.ndarray, t: np.ndarray) -> np.ndarray:
    """Stabilised ATE weights."""
    p_bar = float(t.mean())
    return np.where(t == 1, p_bar / ps, (1 - p_bar) / (1 - ps))


def _weighted_effect(y: np.ndarray, t: np.ndarray, w: np.ndarray) -> float:
    a, b = (t == 1) & (w > 0), (t == 0) & (w > 0)
    return float(np.average(y[a], weights=w[a]) - np.average(y[b], weights=w[b]))


def balance_table(
    df: pd.DataFrame,
    treat: str,
    covariates: Sequence[str],
    weights: np.ndarray | None = None,
) -> pd.DataFrame:
    """Standardised mean difference per covariate, before and after weighting.

    Squares of non-binary covariates are included: a model linear in x can zero the SMD of
    x and leave x**2 badly out of balance.
    """
    t = df[treat].to_numpy().astype(bool)
    w = np.ones(len(df)) if weights is None else np.asarray(weights, float)
    rows = {}
    for c in covariates:
        v = df[c].to_numpy(float)
        variants = [(c, v)]
        if len(np.unique(v)) > 2:
            variants.append((f"{c}^2", v**2))
        for name, x in variants:
            pooled = np.sqrt((x[t].var(ddof=1) + x[~t].var(ddof=1)) / 2) or 1.0
            before = (x[t].mean() - x[~t].mean()) / pooled
            wt, wc = w[t], w[~t]
            if wt.sum() == 0 or wc.sum() == 0:
                after = float("nan")
            else:
                after = (np.average(x[t], weights=wt) - np.average(x[~t], weights=wc)) / pooled
            rows[name] = {"smd_before": float(before), "smd_after": float(after)}
    return pd.DataFrame.from_dict(rows, orient="index")


@dataclass(frozen=True)
class OverlapReport:
    ps_min: float
    ps_max: float
    share_outside_band: float
    ess_treated: float
    ess_control: float
    n_treated: int
    n_control: int
    max_weight_share: float


def _ess(w: np.ndarray) -> float:
    return float(w.sum() ** 2 / (w**2).sum()) if len(w) and (w**2).sum() > 0 else 0.0


def overlap_report(
    ps: np.ndarray, t: np.ndarray, weights: np.ndarray, arm_n: tuple[int, int] | None = None
) -> OverlapReport:
    """Propensity range, share outside the band, effective n per arm, largest weight share.

    `arm_n` overrides the arm sizes the ESS is judged against (matching judges each arm against the
    number of distinct units of that arm that were matched).
    """
    a, b = t == 1, t == 0
    pos = weights > 0
    n_t, n_c = arm_n if arm_n is not None else (int(a.sum()), int(b.sum()))
    return OverlapReport(
        ps_min=float(ps.min()),
        ps_max=float(ps.max()),
        share_outside_band=float(((ps < PS_BAND[0]) | (ps > PS_BAND[1])).mean()),
        ess_treated=_ess(weights[a & pos]),
        ess_control=_ess(weights[b & pos]),
        n_treated=n_t,
        n_control=n_c,
        max_weight_share=float(weights.max() / weights.sum()) if weights.sum() > 0 else 1.0,
    )


def evaluate_checks(
    max_smd_after: float,
    overlap: OverlapReport,
    matched_treated_share: float | None = None,
) -> dict[str, bool]:
    """Each abstain rule -> True when it passes. NaN SMD fails."""
    checks = {
        RULE_SMD: bool(max_smd_after <= MAX_SMD_AFTER),
        RULE_OVERLAP: overlap.share_outside_band <= MAX_OUTSIDE_SHARE,
        RULE_ESS: (
            overlap.ess_treated >= MIN_ESS_FRACTION * overlap.n_treated
            and overlap.ess_control >= MIN_ESS_FRACTION * overlap.n_control
        ),
        RULE_WEIGHT: overlap.max_weight_share <= MAX_WEIGHT_SHARE,
    }
    if matched_treated_share is not None:
        checks[RULE_MATCH] = matched_treated_share >= MIN_MATCHED_TREATED_SHARE
    return checks


def _arrays(df, treat, outcome, cols):
    return (
        df[treat].to_numpy(int),
        df[outcome].to_numpy(float),
        df[cols].to_numpy(float),
    )


def ipw_ate(
    df: pd.DataFrame,
    treat: str,
    outcome: str,
    covariates: Sequence[str],
    timing: Mapping[str, Timing],
    n_boot: int = 200,
    seed: int = 0,
) -> tuple[float, tuple[float, float], float]:
    """Hajek IPW estimate of the ATE with a bootstrap CI (propensity refit every replicate).

    CI is estimate +/- 1.96 bootstrap SE. Returns (effect, (low, high), se).
    """
    cols = check_pre_treatment(covariates, timing)
    t, y, x = _arrays(df, treat, outcome, cols)

    def once(idx: np.ndarray) -> float:
        ti, yi = t[idx], y[idx]
        if ti.min() == ti.max():  # a resample with an empty arm has no effect to estimate
            return float("nan")
        ps = np.clip(_sigmoid(_fit_logit(x[idx], ti.astype(float))), 0.01, 0.99)
        return _weighted_effect(yi, ti, ipw_weights(ps, ti))

    est = once(np.arange(len(t)))
    rng = np.random.default_rng(seed)
    boots = [once(rng.integers(0, len(t), len(t))) for _ in range(n_boot)]
    boots = [b for b in boots if np.isfinite(b)]
    if len(boots) < max(2, MIN_BOOT_SUCCESS * n_boot):
        nan = float("nan")
        return est, (nan, nan), nan  # too few valid replicates: no CI; adjust_effect abstains
    se = float(np.std(boots, ddof=1))
    return est, (est - 1.96 * se, est + 1.96 * se), se


def _match_weights(ps: np.ndarray, t: np.ndarray, caliper_sd: float = CALIPER_SD):
    """Nearest-neighbour matching with replacement on logit(ps), caliper in sd of logit.

    Returns (weights, matched_treated_share). Matched treated weigh 1, a control weighs the
    number of treated matched to it, everything else 0.
    """
    lg = np.log(ps / (1 - ps))
    caliper = caliper_sd * lg.std()
    ti, ci = np.flatnonzero(t == 1), np.flatnonzero(t == 0)
    if len(ti) == 0 or len(ci) == 0:
        return np.zeros(len(t)), 0.0  # an empty arm has nothing to match: abstain, not IndexError
    order = ci[np.argsort(lg[ci])]
    sorted_lg = lg[order]
    pos = np.searchsorted(sorted_lg, lg[ti])
    left = np.clip(pos - 1, 0, len(order) - 1)
    right = np.clip(pos, 0, len(order) - 1)
    pick_left = np.abs(lg[ti] - sorted_lg[left]) <= np.abs(lg[ti] - sorted_lg[right])
    nearest = np.where(pick_left, left, right)
    ok = np.abs(lg[ti] - sorted_lg[nearest]) <= caliper
    w = np.zeros(len(t))
    w[ti[ok]] = 1.0
    np.add.at(w, order[nearest[ok]], 1.0)
    return w, float(ok.mean())


def match_nearest(
    df: pd.DataFrame,
    treat: str,
    outcome: str,
    covariates: Sequence[str],
    timing: Mapping[str, Timing],
    caliper_sd: float = CALIPER_SD,
) -> tuple[float, np.ndarray, float]:
    """ATT by nearest-neighbour matching. Returns (effect, weights, matched_treated_share)."""
    cols = check_pre_treatment(covariates, timing)
    t, y, x = _arrays(df, treat, outcome, cols)
    ps = np.clip(_sigmoid(_fit_logit(x, t.astype(float))), 0.01, 0.99)
    w, share = _match_weights(ps, t, caliper_sd)
    if share == 0:
        return float("nan"), w, share
    return _weighted_effect(y, t, w), w, share


def adjust_effect(
    df: pd.DataFrame,
    treat: str,
    outcome: str,
    covariates: Sequence[str],
    timing: Mapping[str, Timing],
    method: str = "ipw",
    n_boot: int = 200,
    seed: int = 0,
) -> CausalResult:
    """Estimate an effect, or abstain with the reason(s) it cannot be trusted.

    method "ipw" -> ATE; "match" -> ATT. Abstains (effect None) when any rule in
    `evaluate_checks` fails; `checks` lists every rule so the failing one is visible.
    """
    if method not in ("ipw", "match"):
        raise ValueError(method)
    cols = check_pre_treatment(covariates, timing)
    t, y, x = _arrays(df, treat, outcome, cols)
    ps = np.clip(_sigmoid(_fit_logit(x, t.astype(float))), 0.01, 0.99)
    naive = naive_difference(df, treat, outcome)

    if method == "ipw":
        w, share, estimand = ipw_weights(ps, t), None, "ATE"
        arm_n = None
    else:
        w, share = _match_weights(ps, t)
        estimand = "ATT"
        arm_n = (int(((t == 1) & (w > 0)).sum()), int(((t == 0) & (w > 0)).sum()))

    table = balance_table(df, treat, cols, w)
    overlap = overlap_report(ps, t, w, arm_n)
    max_smd = (
        float(table["smd_after"].abs().max()) if table["smd_after"].notna().all() else float("nan")
    )
    checks = evaluate_checks(max_smd, overlap, share)
    failed = [rule for rule, ok in checks.items() if not ok]
    assumptions = (UNMEASURED_CONFOUNDING, "covariates are pre-treatment as declared in `timing`")
    details = {"balance": table, "overlap": overlap, "max_smd_after": max_smd, "propensity": ps}

    if failed:
        return CausalResult(
            f"{method}",
            estimand,
            None,
            None,
            "; ".join(failed),
            assumptions,
            checks,
            details,
            naive,
        )
    if method == "ipw":
        eff, ci, se = ipw_ate(df, treat, outcome, cols, dict.fromkeys(cols, "pre"), n_boot, seed)
        if not np.isfinite(se):
            return CausalResult(
                method,
                estimand,
                None,
                None,
                RULE_BOOT,
                assumptions,
                {**checks, RULE_BOOT: False},
                details,
                naive,
            )
    else:
        eff, _, _ = match_nearest(df, treat, outcome, cols, dict.fromkeys(cols, "pre"))
        rng = np.random.default_rng(seed)
        boots = []
        for _ in range(n_boot):
            idx = rng.integers(0, len(t), len(t))
            bt, by, bx = t[idx], y[idx], x[idx]
            bps = np.clip(_sigmoid(_fit_logit(bx, bt.astype(float))), 0.01, 0.99)
            bw, bshare = _match_weights(bps, bt)
            if bshare > 0:
                boots.append(_weighted_effect(by, bt, bw))
        if len(boots) < max(2, MIN_BOOT_SUCCESS * n_boot):
            return CausalResult(
                method,
                estimand,
                None,
                None,
                RULE_BOOT,
                assumptions,
                {**checks, RULE_BOOT: False},
                details,
                naive,
            )
        se = float(np.std(boots, ddof=1))
        ci = (eff - 1.96 * se, eff + 1.96 * se)
    return CausalResult(
        method,
        estimand,
        float(eff),
        (float(ci[0]), float(ci[1])),
        None,
        assumptions,
        checks,
        details,
        naive,
    )
