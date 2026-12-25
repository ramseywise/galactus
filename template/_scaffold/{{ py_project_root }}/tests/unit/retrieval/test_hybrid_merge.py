"""Unit tests for merge_results (core/retrieval/hybrid.py)."""

from __future__ import annotations

import pytest

from core.retrieval.hybrid import merge_results
from core.retrieval.rerank import Candidate, NoopReranker

LEXICAL = [("a", "A", "lex a", 9.0), ("b", "B", "lex b", 4.0)]
DENSE = [("b", "B", "dense b", 0.9), ("c", "C", "dense c", 0.5)]


class Recorder:
    def __init__(self) -> None:
        self.calls: list[tuple[str, list[Candidate], int]] = []

    def rerank(self, query: str, candidates, k: int) -> list[Candidate]:
        self.calls.append((query, list(candidates), k))
        return list(candidates)[:k]


def _merge(method: str = "rrf", **overrides):
    args = {"query": "q", "method": method, "pool_k": 10, "k": 3, "reranker": NoopReranker()}
    args.update(overrides)
    return merge_results(LEXICAL, DENSE, **args)


@pytest.mark.parametrize("method", ["rrf", "blend"])
def test_an_id_found_by_one_retriever_only_is_kept(method):
    ids = [c[0] for c in _merge(method)]
    assert set(ids) == {"a", "b", "c"}


@pytest.mark.parametrize("method", ["rrf", "blend"])
def test_id_in_both_lists_ranks_first_for_this_pair(method):
    assert _merge(method)[0][0] == "b"


def test_the_returned_score_is_the_fused_score_not_the_dense_score():
    top = _merge("rrf")[0]
    assert top[3] == pytest.approx(1 / 61 + 1 / 62)
    assert top[3] != 0.9
    blended = _merge("blend")[0]
    assert blended[3] == pytest.approx(0.5 * 4 / 9 + 0.5 * 1.0)


def test_the_reranker_is_called_once_with_the_fused_pool_trimmed_to_pool_k():
    recorder = Recorder()
    out = _merge("rrf", pool_k=2, k=1, reranker=recorder)
    assert len(recorder.calls) == 1
    query, pool, k = recorder.calls[0]
    assert (query, k) == ("q", 1)
    assert len(pool) == 2
    assert pool[0][0] == "b"
    assert out == pool[:1]


def test_title_and_text_come_from_the_lexical_entry_when_both_hold_the_id():
    top = _merge("rrf")[0]
    assert top[:3] == ("b", "B", "lex b")
    assert next(c for c in _merge("rrf") if c[0] == "c")[2] == "dense c"


def test_k_truncates_the_result():
    assert len(_merge("rrf", k=2)) == 2


def test_unknown_method_raises_value_error():
    with pytest.raises(ValueError):
        _merge("borda")


def test_both_lists_empty_gives_an_empty_result():
    assert (
        merge_results([], [], query="q", method="rrf", pool_k=5, k=5, reranker=NoopReranker()) == []
    )
