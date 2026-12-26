"""Automate / review / reject: the pair is chosen from data, out of fold, and costed held out."""

from __future__ import annotations

import itertools
import time

import numpy as np
import pytest

from ml.evaluation.band import choose_band
from ml.evaluation.threshold import choose_threshold


def _folds(n: int, k: int = 5):
    idx = np.arange(n)
    return [(np.setdiff1d(idx, idx[i::k]), idx[i::k]) for i in range(k)]


def _calibrated(n=20_000, seed=0):
    rng = np.random.default_rng(seed)
    p = rng.random(n)
    y = (rng.random(n) < p).astype(int)
    return y, p


def _true_cost_per_row(lo, hi, review):
    # For p ~ U(0,1), y ~ Bernoulli(p): exact expected cost per row of the pair.
    return 4.0 * lo**2 / 2 + review * (hi - lo) + (1 - hi) ** 2 / 2


def test_pair_matches_the_closed_form_oracle_on_calibrated_scores():
    y, p = _calibrated()
    band = choose_band(y, p, _folds(len(y)), cost_fp=1.0, cost_fn=4.0, review_cost=0.5)
    assert band.automate_threshold == pytest.approx(0.125, abs=0.05)
    assert band.reject_threshold == pytest.approx(0.5, abs=0.05)
    got = _true_cost_per_row(band.automate_threshold, band.reject_threshold, 0.5)
    assert got == pytest.approx(0.34375, rel=0.01)


def test_band_moves_with_review_cost_and_closes_above_the_error_cost():
    y, p = _calibrated(8000, 1)
    cheap = choose_band(y, p, _folds(len(y)), cost_fp=1.0, cost_fn=4.0, review_cost=0.1)
    dear = choose_band(y, p, _folds(len(y)), cost_fp=1.0, cost_fn=4.0, review_cost=0.7)
    assert (cheap.automate_threshold, cheap.reject_threshold) != (
        dear.automate_threshold,
        dear.reject_threshold,
    )
    cheap_share = next(b for b in cheap.bands if b.name == "review").share
    dear_share = next(b for b in dear.bands if b.name == "review").share
    assert cheap_share > dear_share
    closed = choose_band(y, p, _folds(len(y)), cost_fp=1.0, cost_fn=4.0, review_cost=2.0)
    assert closed.automate_threshold == closed.reject_threshold
    assert closed.empty_by_cost
    assert next(b for b in closed.bands if b.name == "review").n == 0


def test_free_review_has_the_largest_review_share_and_no_higher_cost():
    y, p = _calibrated(6000, 2)
    band = choose_band(y, p, _folds(len(y)), cost_fp=1.0, cost_fn=4.0, review_cost=0.5)
    shares = {pt.review_cost: pt.review_share for pt in band.sweep}
    assert shares[0.0] == max(shares.values())
    costs = {pt.review_cost: pt.total_cost for pt in band.sweep}
    assert costs[0.0] <= costs[0.5]


def test_bands_partition_rows_and_cost_matches_a_by_hand_recomputation():
    y, p = _calibrated(5000, 3)
    band = choose_band(y, p, _folds(len(y)), cost_fp=1.0, cost_fn=4.0, review_cost=0.5)
    auto, rev, rej = band.bands
    assert auto.n + rev.n + rej.n == len(y)
    by_hand = 4.0 * auto.n_positive + 0.5 * rev.n + 1.0 * (rej.n - rej.n_positive)
    assert band.total_cost == pytest.approx(by_hand)
    assert band.total_cost == pytest.approx(auto.cost + rev.cost + rej.cost)


def test_a_folds_pair_does_not_see_that_folds_labels():
    y, p = _calibrated(4000, 4)
    folds = _folds(len(y))
    a = choose_band(y, p, folds, cost_fp=1.0, cost_fn=4.0, review_cost=0.5)
    y2 = y.copy()
    test_idx = folds[1][1]
    y2[test_idx] = 1 - y2[test_idx]
    b = choose_band(y2, p, folds, cost_fp=1.0, cost_fn=4.0, review_cost=0.5)
    assert a.fold_pairs[1] == b.fold_pairs[1]
    assert a.fold_pairs[0] != b.fold_pairs[0] or a.fold_pairs[2] != b.fold_pairs[2]


def test_bad_inputs_raise():
    y, p = _calibrated(1000, 5)
    folds = _folds(len(y))
    with pytest.raises(ValueError):
        choose_band(y, p, folds, cost_fp=1.0, cost_fn=4.0, review_cost=-0.1)
    with pytest.raises(ValueError):
        choose_band(y, p, folds, cost_fp=0.0, cost_fn=4.0, review_cost=0.5)
    with pytest.raises(ValueError):
        choose_band(y, p, folds, cost_fp=1.0, cost_fn=-1.0, review_cost=0.5)
    with pytest.raises(ValueError):
        choose_band(y, p, folds[:1], cost_fp=1.0, cost_fn=4.0, review_cost=0.5)
    idx = np.arange(len(y))
    with pytest.raises(ValueError):
        choose_band(
            y, p, [(idx, idx[:600]), (idx, idx[400:])], cost_fp=1.0, cost_fn=4.0, review_cost=0.5
        )


def test_sweep_has_a_point_per_cost_and_selection_cost_never_falls_with_review_cost():
    y, p = _calibrated(3000, 6)
    costs = (0.0, 0.1, 0.25, 0.5, 0.75, 1.0, 1.5)
    band = choose_band(
        y, p, _folds(len(y)), cost_fp=1.0, cost_fn=4.0, review_cost=0.5, sweep_costs=costs
    )
    assert tuple(pt.review_cost for pt in band.sweep) == costs
    sel = [pt.selection_cost for pt in band.sweep]
    assert all(b >= a - 1e-9 for a, b in itertools.pairwise(sel))


def test_caveat_follows_the_cost_basis():
    y, p = _calibrated(2000, 7)
    stip = choose_band(y, p, _folds(len(y)), cost_fp=1.0, cost_fn=4.0, review_cost=0.5)
    meas = choose_band(
        y, p, _folds(len(y)), cost_fp=1.0, cost_fn=4.0, review_cost=0.5, cost_basis="measured"
    )
    assert "tipulated" in stip.caveat and stip.reviewer_assumption in stip.caveat
    assert meas.caveat is None
    assert (stip.pair_selected_on, stip.costs_measured_on) == ("all rows", "held-out folds")


def test_large_input_returns_quickly():
    rng = np.random.default_rng(0)
    n = 200_000
    p = rng.random(n)
    y = (rng.random(n) < p).astype(int)
    t0 = time.perf_counter()
    choose_band(y, p, _folds(n), cost_fp=1.0, cost_fn=4.0, review_cost=0.5)
    # A guard against a quadratic pass (hours at this n), not a benchmark: 5 s failed on
    # a loaded shared CI runner at 6.4 s (2026-12-26), so the bound leaves headroom.
    assert time.perf_counter() - t0 < 20.0


def test_band_never_worse_than_single_on_selection_rows():
    y, p = _calibrated(3000, 8)
    band = choose_band(y, p, _folds(len(y)), cost_fp=1.0, cost_fn=4.0, review_cost=0.5)
    # Best one-threshold cost on all rows, on the same candidate grid (unique scores).
    best_single = choose_threshold(y, p, cost_fp=1.0, cost_fn=4.0).expected_cost
    assert band.selection_cost <= best_single + 1e-9


def test_constant_scores_report_ties():
    y = np.array([0, 1] * 500)
    band = choose_band(
        y, np.full(1000, 0.3), _folds(1000), cost_fp=1.0, cost_fn=4.0, review_cost=0.5
    )
    assert band.n_candidates == 1
    assert sum(b.n for b in band.bands) == 1000


def test_choice_within_fold_noise_is_flagged_unstable():
    rng = np.random.default_rng(9)
    n = 1500
    noise_p = rng.random(n)
    # The score says nothing about y, and rejecting everything costs about what reviewing
    # everything does: two clearly different choices separated by less than the noise.
    noise_y = (rng.random(n) < 0.5).astype(int)
    noisy = choose_band(noise_y, noise_p, _folds(n), cost_fp=1.0, cost_fn=4.0, review_cost=0.5)
    assert noisy.unstable
    p = rng.random(n)
    sep = choose_band(
        (p > 0.5).astype(int), p, _folds(n), cost_fp=1.0, cost_fn=4.0, review_cost=0.5
    )
    assert not sep.unstable
