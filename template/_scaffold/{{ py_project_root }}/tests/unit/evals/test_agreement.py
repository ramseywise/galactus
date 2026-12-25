"""Hand-computed tests for evals/metrics/agreement.py (stdlib only)."""

from __future__ import annotations

import pytest

from evals.metrics.agreement import agreement, wilson


def test_wilson_8_of_10() -> None:
    lo, hi = wilson(8, 10)  # type: ignore[misc]
    assert lo == pytest.approx(0.490, abs=1e-3)
    assert hi == pytest.approx(0.943, abs=1e-3)


def test_wilson_n_zero_is_none() -> None:
    assert wilson(0, 0) is None


def test_no_pairs_is_none() -> None:
    assert agreement([]) is None


def test_perfect_agreement_two_classes() -> None:
    a = agreement([(True, True)] * 5 + [(False, False)] * 5)
    assert a is not None
    assert a.n == 10
    assert a.observed == 1.0
    assert a.kappa == 1.0
    assert a.tpr == 1.0 and a.tnr == 1.0


def test_single_class_both_sides_kappa_none() -> None:
    a = agreement([(True, True)] * 4)
    assert a is not None
    assert a.kappa is None and a.kappa_ci is None
    assert a.observed == 1.0
    assert a.tnr is None


def test_flipped_rater_balanced_fixture_kappa_minus_one() -> None:
    # Balanced on purpose: kappa = -1 needs equal class marginals.
    a = agreement([(True, False)] * 5 + [(False, True)] * 5)
    assert a is not None
    assert a.observed == 0.0
    assert a.kappa == -1.0
    assert a.tpr == 0.0 and a.tnr == 0.0


def test_kappa_hand_value() -> None:
    # tp=4 fn=1 fp=1 tn=4 -> po=0.8, pe=0.5, kappa=0.6
    a = agreement([(True, True)] * 4 + [(True, False)] + [(False, True)] + [(False, False)] * 4)
    assert a is not None
    assert a.kappa == pytest.approx(0.6)
    assert a.tpr == pytest.approx(0.8)


def test_kappa_interval_clipped_to_unit_range() -> None:
    # Skewed marginals, 4 of 10 agreeing: the mapped lower bound would fall below -1.
    pairs = [(True, True)] * 4 + [(True, False)] * 6
    a = agreement(pairs)
    assert a is not None and a.kappa_ci is not None
    assert a.observed == pytest.approx(0.4)
    assert -1.0 <= a.kappa_ci[0] <= a.kappa_ci[1] <= 1.0
