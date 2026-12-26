"""Power and sample size for proportions, and achieved power at a stated effect.

`required_sample_size` (ab_test.py) covers means via Cohen's d. These cover two-proportion
tests and answer the reverse question: given the n we have, what power did we have to see
the minimum detectable effect? A result whose CI includes 0 at low achieved power is
inconclusive, not evidence of no effect.
"""

from __future__ import annotations

import math


def _cohen_d_unpooled(p0: float, p1: float) -> float:
    if not (0 < p0 < 1 and 0 < p1 < 1) or p0 == p1:
        raise ValueError("p0 and p1 must lie in (0, 1) and differ")
    return abs(p1 - p0) / math.sqrt((p0 * (1 - p0) + p1 * (1 - p1)) / 2)


def required_sample_size_proportions(
    p0: float, p1: float, alpha: float = 0.05, power: float = 0.8
) -> int:
    """Per-arm n for a two-sided two-proportion z-test, unpooled variance:
    n = (z_{a/2} + z_b)^2 (p0(1-p0) + p1(1-p1)) / (p1 - p0)^2."""
    from statsmodels.stats.power import NormalIndPower

    n = NormalIndPower().solve_power(
        effect_size=_cohen_d_unpooled(p0, p1),
        alpha=alpha,
        power=power,
        ratio=1.0,
        alternative="two-sided",
    )
    return math.ceil(n)


def achieved_power_proportions(n_per_arm: int, p0: float, p1: float, alpha: float = 0.05) -> float:
    from statsmodels.stats.power import NormalIndPower

    return float(
        NormalIndPower().power(
            effect_size=_cohen_d_unpooled(p0, p1),
            nobs1=n_per_arm,
            alpha=alpha,
            ratio=1.0,
            alternative="two-sided",
        )
    )


def achieved_power_mean(n_per_arm: int, effect_size: float, alpha: float = 0.05) -> float:
    """Power of the two-sided two-sample t-test at Cohen's d `effect_size`."""
    from statsmodels.stats.power import tt_ind_solve_power

    return float(
        tt_ind_solve_power(
            effect_size=effect_size,
            nobs1=n_per_arm,
            alpha=alpha,
            power=None,
            alternative="two-sided",
        )
    )
