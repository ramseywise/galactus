"""Covariate-timing guard: every covariate must be declared pre or post assignment."""

from __future__ import annotations

import pytest

from ml.causal.guards import (
    PostTreatmentCovariateError,
    UndeclaredCovariateTimingError,
    check_pre_treatment,
)


def test_undeclared_covariate_raises():
    with pytest.raises(UndeclaredCovariateTimingError):
        check_pre_treatment(["mediator"], {})


def test_post_covariate_raises():
    with pytest.raises(PostTreatmentCovariateError):
        check_pre_treatment(["mediator"], {"mediator": "post"})


def test_all_pre_passes():
    check_pre_treatment(["a", "b"], {"a": "pre", "b": "pre", "unused": "post"})


def test_unknown_timing_label_raises():
    with pytest.raises(UndeclaredCovariateTimingError):
        check_pre_treatment(["a"], {"a": "during"})  # type: ignore[dict-item]


def test_empty_covariates_raises():
    with pytest.raises(ValueError):
        check_pre_treatment([], {})
