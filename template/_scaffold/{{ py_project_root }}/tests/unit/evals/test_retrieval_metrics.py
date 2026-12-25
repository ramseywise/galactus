"""Unit tests for recall_at_k, ndcg_at_k and paired_bootstrap_ci (evals/metrics/retrieval.py).

Hand-computed values; pure Python, no index, no model.
"""

from __future__ import annotations

import math

import pytest

from evals.metrics.retrieval import ndcg_at_k, paired_bootstrap_ci, recall_at_k


@pytest.mark.parametrize(
    ("ranked", "expected"),
    [(["a", "x", "y"], 1.0), (["x", "y", "a"], 0.0), (["x", "y", "z"], 0.0)],
)
def test_recall_single_relevant_by_rank(ranked, expected):
    assert recall_at_k({"a"}, ranked, 2) == expected


def test_recall_rank_three_found_at_k_three():
    assert recall_at_k({"a"}, ["x", "y", "a"], 3) == 1.0


def test_recall_two_relevant_one_found():
    assert recall_at_k({"a", "b"}, ["a", "x", "y"], 3) == 0.5


def test_recall_empty_ranking_and_empty_relevant():
    assert recall_at_k({"a"}, [], 5) == 0.0
    assert recall_at_k(set(), ["a"], 5) == 0.0


def test_ndcg_rank_one_is_one():
    assert ndcg_at_k({"a"}, ["a", "x"], 10) == 1.0


def test_ndcg_rank_three_is_half():
    # 1 / log2(4) = 0.5, ideal DCG = 1.
    assert ndcg_at_k({"a"}, ["x", "y", "a"], 10) == pytest.approx(0.5)


def test_ndcg_absent_and_empty_ranking():
    assert ndcg_at_k({"a"}, ["x", "y"], 10) == 0.0
    assert ndcg_at_k({"a"}, [], 10) == 0.0


def test_ndcg_two_relevant_one_found():
    # found at rank 2: 1/log2(3); ideal over two relevant: 1 + 1/log2(3)
    expected = (1 / math.log2(3)) / (1 + 1 / math.log2(3))
    assert ndcg_at_k({"a", "b"}, ["x", "a", "y"], 10) == pytest.approx(expected)


def test_ndcg_more_relevant_than_k_uses_min_in_ideal():
    # k=2, three relevant: ideal = 1 + 1/log2(3); a perfect top 2 scores 1.0
    assert ndcg_at_k({"a", "b", "c"}, ["a", "b", "x"], 2) == pytest.approx(1.0)


def test_ndcg_k_smaller_than_rank():
    assert ndcg_at_k({"a"}, ["x", "y", "a"], 2) == 0.0


def test_ndcg_empty_relevant_is_zero():
    assert ndcg_at_k(set(), ["a"], 10) == 0.0


def test_ndcg_repeated_id_counts_once():
    assert ndcg_at_k({"a"}, ["a", "a", "a"], 10) == 1.0


def test_bootstrap_on_zero_diffs_is_zero_interval():
    assert paired_bootstrap_ci([0.0, 0.0]) == (0.0, 0.0)


def test_bootstrap_on_one_pair_is_none():
    assert paired_bootstrap_ci([0.5]) is None
    assert paired_bootstrap_ci([]) is None


def test_bootstrap_is_seeded_and_brackets_the_mean():
    diffs = [0.1, 0.3, 0.2, 0.4, 0.0, 0.2]
    first = paired_bootstrap_ci(diffs)
    assert first == paired_bootstrap_ci(diffs)
    low, high = first
    assert low <= sum(diffs) / len(diffs) <= high
