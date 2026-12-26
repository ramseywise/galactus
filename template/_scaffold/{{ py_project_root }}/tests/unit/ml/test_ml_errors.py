"""Error slice table: counts beside rates, thin slices not ranked, positional alignment."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from ml.evaluation.errors import (
    MIN_SLICE_COUNT,
    error_slice_table,
    score_deciles,
)
from ml.evaluation.threshold import choose_threshold_out_of_fold, out_of_fold_flags


def _folds(n: int, k: int = 5):
    idx = np.arange(n)
    return [(np.setdiff1d(idx, idx[i::k]), idx[i::k]) for i in range(k)]


def _scores(seed: int = 0, n: int = 500):
    rng = np.random.default_rng(seed)
    y = (rng.random(n) < 0.3).astype(int)
    p = np.clip(0.3 + 0.35 * (y - 0.3) + rng.normal(0, 0.2, n), 0.01, 0.99)
    return y, p


def test_flags_pool_to_the_out_of_fold_confusion_matrix():
    y, p = _scores()
    folds = _folds(len(y))
    flags, fold_thresholds = out_of_fold_flags(y, p, folds, cost_fp=1.0, cost_fn=4.0)
    ref = choose_threshold_out_of_fold(y, p, folds, cost_fp=1.0, cost_fn=4.0)
    assert int((flags & (y == 1)).sum()) == ref.true_positives
    assert int((flags & (y == 0)).sum()) == ref.false_positives
    assert int((~flags & (y == 1)).sum()) == ref.false_negatives
    assert int((~flags & (y == 0)).sum()) == ref.true_negatives
    assert fold_thresholds == ref.fold_thresholds


def test_no_row_is_flagged_at_a_threshold_chosen_on_its_own_fold():
    from ml.evaluation.threshold import choose_threshold

    y, p = _scores(1)
    folds = _folds(len(y))
    flags, _ = out_of_fold_flags(y, p, folds, cost_fp=1.0, cost_fn=4.0)
    test_idx = folds[2][1]
    rest = np.setdiff1d(np.arange(len(y)), test_idx)
    t = choose_threshold(y[rest], p[rest], cost_fp=1.0, cost_fn=4.0).threshold
    assert np.array_equal(flags[test_idx], p[test_idx] >= t)


def test_bad_folds_raise():
    y, p = _scores()
    idx = np.arange(len(y))
    overlap = [(idx, idx[:300]), (idx, idx[200:])]
    gap = [(idx, idx[:100]), (idx, idx[100:300])]
    for bad in (overlap, gap):
        with pytest.raises(ValueError):
            out_of_fold_flags(y, p, bad, cost_fp=1.0, cost_fn=4.0)


def _planted(n_bad: int = 150):
    """Levels a, b clean; level bad has all positives missed (flag False everywhere)."""
    rng = np.random.default_rng(3)
    levels, y, flagged = [], [], []
    for name, n in (("a", 400), ("b", 400), ("bad", n_bad)):
        yy = (rng.random(n) < 0.4).astype(int)
        levels += [name] * n
        y += yy.tolist()
        flagged += (yy == 1).tolist() if name != "bad" else [False] * n
    y, flagged = np.array(y), np.array(flagged)
    frame = pd.DataFrame({"seg": levels})
    return y, flagged, frame


def test_planted_bad_slice_ranks_first_with_its_count():
    y, flagged, frame = _planted()
    table = error_slice_table(
        y,
        flagged,
        frame,
        ["seg"],
        deciles=score_deciles(np.arange(len(y))),
        cost_fp=1.0,
        cost_fn=4.0,
    )
    first = table.ranked()[0]
    assert (first.column, first.level, first.n) == ("seg", "bad", 150)
    assert first.fnr == 1.0


def test_slice_table_finds_the_planted_bad_slice():
    # A 3x error rate in one level (not total failure): it still ranks first.
    rng = np.random.default_rng(7)
    n = 1500
    seg = rng.choice(["x", "y", "z"], n)
    y = (rng.random(n) < 0.4).astype(int)
    miss = np.where(seg == "z", 0.6, 0.2)
    flagged = np.where(y == 1, rng.random(n) > miss, rng.random(n) < 0.05)
    table = error_slice_table(
        y,
        flagged,
        pd.DataFrame({"seg": seg}),
        ["seg"],
        deciles=score_deciles(rng.random(n)),
        cost_fp=1.0,
        cost_fn=4.0,
    )
    top = next(r for r in table.ranked() if r.column == "seg")
    assert top.level == "z"


def test_thin_slice_is_not_ranked_even_with_the_worst_rate():
    y, flagged, frame = _planted(n_bad=40)
    table = error_slice_table(
        y,
        flagged,
        frame,
        ["seg"],
        deciles=score_deciles(np.arange(len(y))),
        cost_fp=1.0,
        cost_fn=4.0,
    )
    thin = next(r for r in table.rows if r.level == "bad")
    assert thin.low_count and thin.n == 40
    assert all(r.level != "bad" for r in table.ranked())
    assert MIN_SLICE_COUNT == 100


def test_rows_of_one_column_sum_to_the_table():
    y, flagged, frame = _planted()
    table = error_slice_table(
        y,
        flagged,
        frame,
        ["seg"],
        deciles=score_deciles(np.arange(len(y))),
        cost_fp=1.0,
        cost_fn=4.0,
    )
    seg_rows = [r for r in table.rows if r.column == "seg"]
    assert sum(r.n for r in seg_rows) == len(y)
    assert sum(r.cost for r in seg_rows) == pytest.approx(table.total_cost)
    by_hand = 1.0 * int((flagged & (y == 0)).sum()) + 4.0 * int((~flagged & (y == 1)).sum())
    assert table.total_cost == by_hand


def test_wide_absent_and_single_level_columns_are_skipped_with_reasons():
    n = 300
    frame = pd.DataFrame(
        {
            "wide": [f"v{i % 25}" for i in range(n)],
            "one": ["k"] * n,
            "allnan": [np.nan] * n,
            "ok": ["p", "q"] * (n // 2),
        }
    )
    y = np.arange(n) % 2
    table = error_slice_table(
        y,
        np.zeros(n, bool),
        frame,
        ["wide", "ghost", "one", "allnan", "ok"],
        deciles=score_deciles(np.arange(n)),
        cost_fp=1.0,
        cost_fn=1.0,
    )
    assert table.skipped == {
        "wide": "too many levels",
        "ghost": "absent",
        "one": "one level",
        "allnan": "one level",
    }


def test_absent_slice_column_is_listed_as_skipped():
    n = 200
    table = error_slice_table(
        np.arange(n) % 2,
        np.zeros(n, bool),
        pd.DataFrame({"a": ["u", "v"] * 100}),
        ["a", "missing_col"],
        deciles=score_deciles(np.arange(n)),
        cost_fp=1.0,
        cost_fn=1.0,
    )
    assert table.skipped == {"missing_col": "absent"}
    assert {r.column for r in table.rows} == {"a", "score_decile"}


def test_deciles_on_tied_scores_give_one_bin():
    d = score_deciles(np.full(1000, 0.3))
    assert d.nunique() == 1
    mixed = score_deciles(np.r_[np.zeros(900), np.linspace(0.1, 1, 100)])
    assert 1 <= mixed.nunique() <= 10


def test_missing_values_form_their_own_level():
    n = 400
    col = np.array(["a", None, "b", np.nan] * 100, dtype=object)
    table = error_slice_table(
        np.arange(n) % 2,
        np.zeros(n, bool),
        pd.DataFrame({"c": col}),
        ["c"],
        deciles=score_deciles(np.arange(n)),
        cost_fp=1.0,
        cost_fn=1.0,
    )
    levels = {r.level for r in table.rows if r.column == "c"}
    assert levels == {"a", "b", "(missing)"}


def test_slice_with_few_positives_is_not_ranked():
    rng = np.random.default_rng(0)
    n = 1000
    seg = np.array(["rare"] * 500 + ["common"] * 500)
    y = np.r_[(np.arange(500) < 5).astype(int), (rng.random(500) < 0.4).astype(int)]
    table = error_slice_table(
        y,
        np.zeros(n, bool),
        pd.DataFrame({"seg": seg}),
        ["seg"],
        deciles=score_deciles(rng.random(n)),
        cost_fp=1.0,
        cost_fn=4.0,
    )
    rare = next(r for r in table.rows if r.level == "rare")
    assert rare.low_count and rare.n == 500
    assert all(r.level != "rare" for r in table.ranked())


def test_undefined_rate_is_none_and_low_count_rows_carry_no_rate():
    n = 400
    seg = np.array(["nopos"] * 200 + ["ok"] * 200)
    y = np.r_[np.zeros(200, int), np.arange(200) % 2]
    table = error_slice_table(
        y,
        np.zeros(n, bool),
        pd.DataFrame({"seg": seg}),
        ["seg"],
        deciles=score_deciles(np.arange(n)),
        cost_fp=1.0,
        cost_fn=4.0,
    )
    row = next(r for r in table.rows if r.level == "nopos")
    assert row.low_count and row.fnr is None and row.fpr is None
    assert row.cost is None and row.cost_per_row is None and row.error_rate is None


def test_gapped_index_gives_the_same_table_as_a_reset_index():
    y, flagged, frame = _planted()
    perm = np.random.default_rng(0).permutation(len(y))
    gapped = frame.copy()
    gapped.index = perm * 3 + 7
    a = error_slice_table(
        y,
        flagged,
        frame,
        ["seg"],
        deciles=score_deciles(np.arange(len(y))),
        cost_fp=1.0,
        cost_fn=4.0,
    )
    b = error_slice_table(
        y,
        flagged,
        gapped,
        ["seg"],
        deciles=score_deciles(np.arange(len(y))),
        cost_fp=1.0,
        cost_fn=4.0,
    )
    assert a == b


def test_length_mismatch_raises():
    with pytest.raises(ValueError):
        error_slice_table(
            np.zeros(10),
            np.zeros(9, bool),
            pd.DataFrame({"a": range(10)}),
            ["a"],
            deciles=score_deciles(np.arange(10)),
            cost_fp=1.0,
            cost_fn=1.0,
        )
