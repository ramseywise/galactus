"""Pure aggregate metrics over per-query retrieval ranks.

A "rank" is the 1-indexed position of the expected/relevant document within the
top-k results returned for a query, or ``None`` if it did not appear at all.
"""

from __future__ import annotations

import math
import random
from collections.abc import Collection, Sequence


def hit_rate(ranks: list[int | None]) -> float:
    """Fraction of queries where the expected result appeared anywhere in top-k.

    >>> hit_rate([1, None, 3])
    0.6666666666666666
    >>> hit_rate([None, None])
    0.0
    >>> hit_rate([])
    0.0
    """
    if not ranks:
        return 0.0
    hits = sum(1 for rank in ranks if rank is not None)
    return hits / len(ranks)


def mean_reciprocal_rank(ranks: list[int | None]) -> float:
    """Mean of ``1/rank`` for hits (0 for misses), averaged over all queries.

    Ranks are 1-indexed: a hit at rank 1 contributes 1.0, a hit at rank 2
    contributes 0.5, a miss (``None``) contributes 0.0.

    >>> mean_reciprocal_rank([1, 2, None])
    0.5
    >>> mean_reciprocal_rank([None, None])
    0.0
    >>> mean_reciprocal_rank([])
    0.0
    """
    if not ranks:
        return 0.0
    reciprocal_ranks = [1.0 / rank if rank is not None else 0.0 for rank in ranks]
    return sum(reciprocal_ranks) / len(ranks)


def recall_at_k(relevant: Collection[str], ranked: Sequence[str], k: int) -> float:
    """Fraction of the relevant ids found in the top ``k`` of a ranked id list.

    Returns 0.0 when ``relevant`` is empty (nothing to find, so nothing found).

    >>> recall_at_k({"a", "b"}, ["a", "x", "b"], 1)
    0.5
    >>> recall_at_k({"a", "b"}, ["a", "x", "b"], 3)
    1.0
    >>> recall_at_k(set(), ["a"], 5)
    0.0
    """
    if not relevant:
        return 0.0
    top = set(ranked[: max(k, 0)])
    return len(top & set(relevant)) / len(set(relevant))


def ndcg_at_k(relevant: Collection[str], ranked: Sequence[str], k: int) -> float:
    """Normalised discounted cumulative gain at ``k`` with binary relevance.

    Gain is 1 for a relevant id and 0 otherwise, discounted by ``log2(rank + 1)``.
    The ideal list holds ``min(len(relevant), k)`` relevant ids at the top. Repeated
    ids in ``ranked`` count once, at their first position. Returns 0.0 when
    ``relevant`` is empty.

    >>> ndcg_at_k({"a"}, ["a", "x"], 10)
    1.0
    >>> round(ndcg_at_k({"a"}, ["x", "y", "a"], 10), 4)
    0.5
    >>> ndcg_at_k(set(), ["a"], 10)
    0.0
    """
    wanted = set(relevant)
    if not wanted or k <= 0:
        return 0.0
    seen: set[str] = set()
    dcg = 0.0
    for position, item in enumerate(ranked[:k], start=1):
        if item in wanted and item not in seen:
            dcg += 1.0 / math.log2(position + 1)
        seen.add(item)
    ideal = sum(1.0 / math.log2(position + 1) for position in range(1, min(len(wanted), k) + 1))
    return dcg / ideal


def paired_bootstrap_ci(
    diffs: Sequence[float], n: int = 2000, seed: int = 0
) -> tuple[float, float] | None:
    """Seeded 95% percentile interval of the mean of paired differences.

    Returns ``None`` for fewer than two pairs: an interval needs at least two.

    >>> paired_bootstrap_ci([0.0, 0.0])
    (0.0, 0.0)
    >>> paired_bootstrap_ci([1.0]) is None
    True
    """
    if len(diffs) < 2:
        return None
    rng = random.Random(seed)
    size = len(diffs)
    means = sorted(sum(rng.choices(diffs, k=size)) / size for _ in range(n))
    return means[int(0.025 * n)], means[int(0.975 * n) - 1]
