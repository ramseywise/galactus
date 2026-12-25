"""Rank fusion over ranked lists of ``(id, score)``. Pure: no index, no model, no I/O.

Two methods, both returning ``(id, fused_score)`` best first. The id is the final tie-break
of the fused output and nothing else: neither method injects an order into a tied group before
fusing, so a flat list adds the same amount to every id it holds.
"""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Sequence

Ranking = Sequence[tuple[str, float]]

# Fused scores are rounded so that sums taken in a different order tie, then break by id.
_ROUND = 12


def _finish(totals: dict[str, float]) -> list[tuple[str, float]]:
    fused = [(item, round(score, _ROUND)) for item, score in totals.items()]
    fused.sort(key=lambda pair: (-pair[1], pair[0]))
    return fused


def reciprocal_rank_fusion(rankings: Sequence[Ranking], k: int = 60) -> list[tuple[str, float]]:
    """Sum ``1 / (k + rank)`` over the rankings that hold an id.

    A rank is ``1 +`` the number of items in the same ranking with a strictly higher score, so
    items with equal scores share the best rank of their tied group. An id repeated inside one
    ranking counts once, at its best rank. An id found in one ranking only still appears.

    >>> [(i, round(s, 6)) for i, s in reciprocal_rank_fusion([[("a", 2.0), ("b", 1.0)], [("b", 5.0), ("a", 4.0)]])]
    [('a', 0.032522), ('b', 0.032522)]
    """
    totals: dict[str, float] = {}
    for ranking in rankings:
        # Sorted once, so each rank is a binary search and not a pass over the ranking.
        ordered = sorted(score for _, score in ranking)
        best: dict[str, int] = {}
        for item, score in ranking:
            rank = 1 + len(ordered) - bisect_right(ordered, score)
            if item not in best or rank < best[item]:
                best[item] = rank
        for item, rank in best.items():
            totals[item] = totals.get(item, 0.0) + 1.0 / (k + rank)
    return _finish(totals)


def weighted_blend(
    rankings: Sequence[Ranking], weights: Sequence[float]
) -> list[tuple[str, float]]:
    """Weighted sum of each ranking's scores divided by that ranking's maximum.

    A ranking whose maximum is at most 0 contributes 0 to every id (no division). A negative
    score in a ranking with a positive maximum counts as 0. Weights are used as given and are
    not normalised, so they need not sum to 1. An id found in one ranking only still appears.

    >>> weighted_blend([[("a", 4.0), ("b", 2.0)], [("b", 1.0)]], [0.5, 0.5])
    [('b', 0.75), ('a', 0.5)]
    """
    if len(weights) != len(rankings):
        raise ValueError("weights must have one entry per ranking")
    totals: dict[str, float] = {}
    for ranking, weight in zip(rankings, weights, strict=True):
        best: dict[str, float] = {}
        for item, score in ranking:
            best[item] = max(score, best.get(item, score))
        top = max(best.values(), default=0.0)
        for item, score in best.items():
            share = weight * max(score, 0.0) / top if top > 0 else 0.0
            totals[item] = totals.get(item, 0.0) + share
    return _finish(totals)
