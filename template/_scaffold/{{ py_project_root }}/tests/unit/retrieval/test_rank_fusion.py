"""Unit tests for reciprocal_rank_fusion and weighted_blend (core/retrieval/fusion.py)."""

from __future__ import annotations

import pytest

from core.retrieval.fusion import reciprocal_rank_fusion, weighted_blend


def _ids(fused: list[tuple[str, float]]) -> list[str]:
    return [item for item, _ in fused]


def test_rrf_hand_computed_value():
    fused = dict(reciprocal_rank_fusion([[("a", 2.0), ("b", 1.0)], [("b", 5.0), ("a", 4.0)]]))
    assert fused["a"] == pytest.approx(1 / 61 + 1 / 62)
    assert fused["b"] == pytest.approx(1 / 62 + 1 / 61)


def test_rrf_id_in_one_ranking_only_still_appears():
    fused = dict(reciprocal_rank_fusion([[("a", 1.0)], [("b", 1.0)]]))
    assert set(fused) == {"a", "b"}
    assert fused["a"] == pytest.approx(1 / 61)


def test_rrf_empty_ranking_among_non_empty_and_all_empty():
    assert _ids(reciprocal_rank_fusion([[], [("a", 1.0)]])) == ["a"]
    assert reciprocal_rank_fusion([[], []]) == []
    assert reciprocal_rank_fusion([]) == []


def test_rrf_equal_fused_scores_break_by_id():
    fused = reciprocal_rank_fusion([[("b", 2.0), ("a", 1.0)], [("a", 2.0), ("b", 1.0)]])
    assert _ids(fused) == ["a", "b"]


def test_rrf_ties_in_one_list_follow_the_other_list():
    # a and b tie in list one (rank 1 each); list two puts b first.
    fused = reciprocal_rank_fusion([[("a", 1.0), ("b", 1.0)], [("b", 3.0), ("a", 2.0)]])
    assert _ids(fused) == ["b", "a"]


def test_rrf_flat_list_adds_the_same_amount_to_every_id():
    flat = [("a", 0.5), ("b", 0.5), ("c", 0.5)]
    only_flat = dict(reciprocal_rank_fusion([flat]))
    assert all(v == pytest.approx(1 / 61) for v in only_flat.values())
    assert set(only_flat) == {"a", "b", "c"}
    # And it leaves the other list's order alone, whatever order the flat list is in.
    for flat_order in (flat, list(reversed(flat))):
        fused = reciprocal_rank_fusion([[("c", 3.0), ("b", 2.0), ("a", 1.0)], flat_order])
        assert _ids(fused) == ["c", "b", "a"]


def test_blend_hand_computed_and_one_sided_ids():
    fused = dict(weighted_blend([[("a", 4.0), ("b", 2.0)], [("b", 1.0)]], [0.5, 0.5]))
    assert fused == {"a": pytest.approx(0.5), "b": pytest.approx(0.75)}
    assert set(dict(weighted_blend([[("a", 1.0)], [("b", 1.0)]], [0.5, 0.5]))) == {"a", "b"}


def test_blend_empty_rankings():
    assert weighted_blend([[], [("a", 1.0)]], [0.5, 0.5]) == [("a", 0.5)]
    assert weighted_blend([[], []], [0.5, 0.5]) == []


def test_blend_equal_scores_break_by_id():
    fused = weighted_blend([[("b", 1.0), ("a", 1.0)]], [1.0])
    assert _ids(fused) == ["a", "b"]


def test_blend_flat_list_adds_the_same_amount_to_every_id():
    fused = dict(weighted_blend([[("a", 0.7), ("b", 0.7)], [("a", 2.0), ("b", 1.0)]], [0.5, 0.5]))
    assert fused["a"] - fused["b"] == pytest.approx(0.5 * (1.0 - 0.5))


def test_blend_all_zero_list_contributes_nothing():
    fused = weighted_blend([[("a", 0.0), ("b", 0.0)], [("b", 2.0), ("a", 1.0)]], [0.5, 0.5])
    assert _ids(fused) == ["b", "a"]
    assert dict(fused) == {"a": pytest.approx(0.25), "b": pytest.approx(0.5)}


def test_blend_all_negative_list_does_not_change_the_other_order():
    other = [("a", 2.0), ("b", 1.0)]
    for negative in ([("b", -1.0), ("a", -5.0)], [("a", -1.0), ("b", -5.0)]):
        assert _ids(weighted_blend([negative, other], [0.5, 0.5])) == ["a", "b"]


def test_blend_weights_are_not_normalised():
    fused = dict(weighted_blend([[("a", 1.0)], [("a", 1.0)]], [1.0, 1.0]))
    assert fused["a"] == pytest.approx(2.0)


def test_blend_weight_count_must_match():
    with pytest.raises(ValueError):
        weighted_blend([[("a", 1.0)]], [0.5, 0.5])


def test_rrf_ranks_equal_a_count_of_strictly_higher_scores():
    """The rank is found by binary search; this is the definition it has to agree with,
    on a list with ties, a repeated id and negative scores."""
    scores = [3.0, 1.0, 3.0, -2.0, 0.0, 1.0, 7.5, 0.0, 3.0, -2.0]
    ranking = [(f"id{i % 7}", s) for i, s in enumerate(scores)]
    expected: dict[str, int] = {}
    for item, score in ranking:
        rank = 1 + sum(1 for _, other in ranking if other > score)
        expected[item] = min(rank, expected.get(item, rank))
    fused = dict(reciprocal_rank_fusion([ranking], k=60))
    assert fused == {item: round(1.0 / (60 + rank), 12) for item, rank in expected.items()}
