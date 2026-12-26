"""Covariate-timing guard shared by CUPED, propensity and DiD adjustment.

A covariate measured after assignment can be caused by the treatment (a mediator), and
adjusting for it removes part of the effect or opens a collider path. So the caller must
*declare* the timing of every covariate; a missing declaration is an error, not a pass.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Literal

Timing = Literal["pre", "post"]


class PostTreatmentCovariateError(ValueError):
    """A covariate declared `post` (measured after assignment) was used for adjustment."""


class UndeclaredCovariateTimingError(ValueError):
    """A covariate has no `pre`/`post` entry in the timing map."""


def check_pre_treatment(covariates: Iterable[str], timing: Mapping[str, Timing]) -> list[str]:
    """Return the covariate list when every entry is declared `pre`; raise otherwise."""
    cols = list(covariates)
    if not cols:
        raise ValueError("no covariates given")
    undeclared = sorted(c for c in cols if timing.get(c) not in ("pre", "post"))
    if undeclared:
        raise UndeclaredCovariateTimingError(undeclared)
    post = sorted(c for c in cols if timing[c] == "post")
    if post:
        raise PostTreatmentCovariateError(post)
    return cols
