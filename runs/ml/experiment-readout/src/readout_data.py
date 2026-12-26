"""Seeded synthetic datasets with a known true effect, one per readout section.

Synthetic by design: no in-repo dataset has a treatment/control split with a known effect.
Every frame ships a covariate timing map (`pre` / `post`), because the estimators refuse
undeclared covariates.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

TRUE_RANDOMISED = 0.12
TRUE_CONFOUNDED = 0.30
TRUE_DID = 2.0
TRUE_RDD = 1.5


@dataclass
class Dataset:
    name: str
    frame: pd.DataFrame
    truth: float
    timing: dict[str, str] = field(default_factory=dict)
    note: str = ""


def randomised(
    n: int = 40_000,
    seed: int = 0,
    treated_share: float = 0.5,
    rho: float = 0.70,
    effect: float = TRUE_RANDOMISED,
    name: str = "randomised",
) -> Dataset:
    """One randomised arm with a pre-period covariate (CUPED, sequential looks, SRM, power)."""
    rng = np.random.default_rng(seed)
    x = rng.normal(size=n)
    t = (rng.uniform(size=n) < treated_share).astype(int)
    y = rho * x + np.sqrt(1 - rho**2) * rng.normal(size=n) + effect * t
    spend = np.exp(0.5 * rng.normal(size=n) + 0.5 * effect * t)  # skewed secondary metric
    converted = (rng.uniform(size=n) < 0.10 + 0.02 * t).astype(int)
    df = pd.DataFrame({"x_pre": x, "t": t, "y": y, "spend": spend, "converted": converted})
    return Dataset(name, df, effect, {"x_pre": "pre"}, "randomised, pre-period covariate")


def confounded(
    n: int = 20_000,
    seed: int = 0,
    a1: float = 0.8,
    a2: float = 0.5,
    name: str = "confounded",
    nonlinear: bool = False,
) -> Dataset:
    """Opt-in treatment driven by x1, x2, which also drive the outcome. ATE = ATT = 0.30."""
    rng = np.random.default_rng(seed)
    x1, x2 = rng.normal(size=n), rng.normal(size=n)
    if nonlinear:
        logit, y0 = 1.2 * x1**2 - 1.2 + 0.5 * x2, 0.8 * x1**2 + 0.4 * x2
    else:
        logit, y0 = a1 * x1 + a2 * x2, 0.8 * x1 + 0.4 * x2
    t = (rng.uniform(size=n) < 1 / (1 + np.exp(-logit))).astype(int)
    y = TRUE_CONFOUNDED * t + y0 + rng.normal(size=n)
    df = pd.DataFrame({"x1": x1, "x2": x2, "t": t, "y": y})
    return Dataset(
        name, df, TRUE_CONFOUNDED, {"x1": "pre", "x2": "pre"}, "opt-in, confounded by x1 and x2"
    )


def confounded_nonoverlap(n: int = 20_000, seed: int = 0) -> Dataset:
    d = confounded(n, seed, a1=1.9, a2=0.6, name="confounded_nonoverlap")
    d.note = "opt-in with near-deterministic assignment: poor overlap"
    return d


def confounded_nonlinear(n: int = 20_000, seed: int = 0) -> Dataset:
    d = confounded(n, seed, name="confounded_nonlinear", nonlinear=True)
    d.note = "propensity depends on x1**2; the model is linear in x1"
    return d


def confounded_hidden(n: int = 20_000, seed: int = 0) -> Dataset:
    """A confounder `u` drives both treatment and outcome and is NOT in the covariates."""
    rng = np.random.default_rng(seed)
    x1, u = rng.normal(size=n), rng.normal(size=n)
    t = (rng.uniform(size=n) < 1 / (1 + np.exp(-(0.5 * x1 + 0.9 * u)))).astype(int)
    y = TRUE_CONFOUNDED * t + 0.6 * x1 + 0.9 * u + rng.normal(size=n)
    df = pd.DataFrame({"x1": x1, "t": t, "y": y})  # u deliberately absent
    return Dataset(
        "confounded_hidden", df, TRUE_CONFOUNDED, {"x1": "pre"}, "unmeasured confounder u left out"
    )


def did_panel(
    n_units: int = 100,
    seed: int = 0,
    differential_trend: float = 0.0,
    periods: int = 10,
    post_start: int = 6,
    name: str = "did",
) -> Dataset:
    """Two groups over time; unit random effects and a unit-specific post shock (serial correlation)."""
    rng = np.random.default_rng(seed)
    g = (np.arange(n_units) % 2).astype(int)
    u = rng.normal(size=n_units)
    v = rng.normal(scale=2.0, size=n_units)
    parts = []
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
        parts.append(pd.DataFrame({"unit": np.arange(n_units), "t": t, "g": g, "y": y}))
    return Dataset(
        name, pd.concat(parts, ignore_index=True), TRUE_DID, {}, f"post_start={post_start}"
    )


def did_violated(n_units: int = 100, seed: int = 0) -> Dataset:
    d = did_panel(n_units, seed, differential_trend=0.3, name="did_violated")
    d.note = "treated group already trending apart before the policy"
    return d


def rdd(n: int = 20_000, seed: int = 0) -> Dataset:
    rng = np.random.default_rng(seed)
    r = rng.normal(size=n)
    d = (r >= 0).astype(float)
    y = TRUE_RDD * d + r + rng.normal(size=n)
    return Dataset("rdd", pd.DataFrame({"r": r, "y": y}), TRUE_RDD, {}, "sharp cutoff at 0")
