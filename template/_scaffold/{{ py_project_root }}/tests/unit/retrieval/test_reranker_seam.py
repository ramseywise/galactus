"""Unit tests for the reranker seam (core/retrieval/rerank.py)."""

from __future__ import annotations

from core.retrieval.rerank import NoopReranker, Reranker

CANDIDATES = [("a", "A", "text a", 0.9), ("b", "B", "text b", 0.8), ("c", "C", "text c", 0.7)]


def test_noop_keeps_order_and_truncates_to_k():
    assert NoopReranker().rerank("q", CANDIDATES, 2) == CANDIDATES[:2]


def test_noop_with_k_larger_than_the_list_returns_all():
    assert NoopReranker().rerank("q", CANDIDATES, 10) == CANDIDATES


def test_noop_with_no_candidates_or_zero_k():
    assert NoopReranker().rerank("q", [], 5) == []
    assert NoopReranker().rerank("q", CANDIDATES, 0) == []


def test_noop_does_not_mutate_its_input():
    pool = list(CANDIDATES)
    NoopReranker().rerank("q", pool, 1)
    assert pool == CANDIDATES


def test_noop_satisfies_the_protocol():
    reranker: Reranker = NoopReranker()
    assert reranker.rerank("q", CANDIDATES, 1) == CANDIDATES[:1]
