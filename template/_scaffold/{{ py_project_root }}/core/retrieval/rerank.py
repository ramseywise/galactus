"""The reranker seam: a protocol for a model-based reranker, and a no-op that ships.

A candidate is ``(id, title, text, score)``. A reranker receives the query, the fused pool and
``k``, and returns at most ``k`` candidates best first. This slice ships the seam and the no-op
only; a model-based reranker is a later change that adds a dependency and a model download.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol

Candidate = tuple[str, str, str, float]


class Reranker(Protocol):
    """Anything that reorders a candidate pool for a query."""

    def rerank(self, query: str, candidates: Sequence[Candidate], k: int) -> list[Candidate]: ...


class NoopReranker:
    """Keeps the order it is given and truncates to ``k``."""

    def rerank(self, query: str, candidates: Sequence[Candidate], k: int) -> list[Candidate]:
        return list(candidates[: max(k, 0)])
