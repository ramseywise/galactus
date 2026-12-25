"""Merge a lexical and a dense result list into one. Pure: it takes lists, not retrievers.

The two lists are fused by id with one of the methods in ``fusion``, the best ``pool_k`` go to
the reranker, and the top ``k`` come back. Scores in the result are the fused scores.
"""

from __future__ import annotations

from collections.abc import Sequence

from core.retrieval.fusion import reciprocal_rank_fusion, weighted_blend
from core.retrieval.rerank import Candidate, Reranker

METHODS = ("rrf", "blend")
BLEND_WEIGHTS = (0.5, 0.5)


def merge_results(
    lexical: Sequence[Candidate],
    dense: Sequence[Candidate],
    *,
    query: str,
    method: str,
    pool_k: int,
    k: int,
    reranker: Reranker,
) -> list[Candidate]:
    """Fuse ``lexical`` and ``dense`` by id, trim to ``pool_k``, rerank, return the top ``k``.

    ``method`` is ``"rrf"`` or ``"blend"``; anything else raises ``ValueError``. An id found by
    one retriever only is kept. Title and text come from the lexical entry when both lists hold
    the id, the dense entry otherwise.
    """
    if method not in METHODS:
        raise ValueError(f"unknown fusion method {method!r}; expected one of {METHODS}")
    rankings = [[(c[0], c[3]) for c in lexical], [(c[0], c[3]) for c in dense]]
    if method == "rrf":
        fused = reciprocal_rank_fusion(rankings)
    else:
        fused = weighted_blend(rankings, BLEND_WEIGHTS)
    body: dict[str, tuple[str, str]] = {}
    for item_id, title, text, _ in [*dense, *lexical]:  # lexical last, so it wins
        body[item_id] = (title, text)
    pool = [(item_id, *body[item_id], score) for item_id, score in fused[: max(pool_k, 0)]]
    return reranker.rerank(query, pool, k)
