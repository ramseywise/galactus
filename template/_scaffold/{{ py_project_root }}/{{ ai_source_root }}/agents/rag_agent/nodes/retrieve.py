from __future__ import annotations

import logging
import time
from pathlib import Path

from agents.rag_agent.confidence import ConfidenceSignal
from agents.rag_agent.schema import Source
from agents.rag_agent.settings import settings
from agents.rag_agent.state import State
from agents.rag_agent.vectorstore import get_vector_index
from guardrails.guards import filter_content

log = logging.getLogger(__name__)


def _hybrid(message: str, dense: list[tuple[str, str, str, float]]):
    """Fuse the dense list with the DuckDB FTS list. Imports stay here so dense mode
    never needs ``core`` or the lexical index."""
    try:
        from core.pipelines.corpus.index import search
        from core.retrieval.hybrid import merge_results
        from core.retrieval.rerank import NoopReranker
    except ImportError as exc:
        # A project rendered without the corpus pipeline has rag_agent but not these.
        raise RuntimeError(
            f"retrieval_mode=hybrid needs {exc.name}, which this project does not have. "
            "Hybrid retrieval is only available in a project rendered with the corpus "
            "pipeline (core/pipelines/corpus and core/retrieval); set retrieval_mode=dense."
        ) from exc

    lexical_path = settings.rag_lexical_db_path
    if not Path(lexical_path).is_file():
        raise RuntimeError(
            f"retrieval_mode=hybrid needs the lexical index at {lexical_path}, which does not "
            "exist. Run `make rag-ingest` with retrieval_mode=hybrid to build it; ingest in "
            "dense mode does not build the lexical index."
        )
    pool_k = settings.retrieval_pool_k
    lexical = [(r.id, r.title, r.text, r.score) for r in search(lexical_path, message, k=pool_k)]
    fused = merge_results(
        lexical,
        dense,
        query=message,
        method=settings.fusion_method,
        pool_k=pool_k,
        k=settings.retrieval_top_k,
        reranker=NoopReranker(),
    )
    return fused, len(lexical)


def retrieve_node(state: State) -> dict:
    message = state["message"]
    start = time.perf_counter()
    hybrid = settings.retrieval_mode == "hybrid"
    k = settings.retrieval_pool_k if hybrid else settings.retrieval_top_k
    dense = get_vector_index().similarity_search(message, k=k)
    lexical_hits = 0
    results = dense
    if hybrid:
        results, lexical_hits = _hybrid(message, dense)
    retrieve_ms = (time.perf_counter() - start) * 1000.0

    sources = [Source(id=rid, title=title, score=score) for rid, title, _, score in results]
    # Retrieved text is untrusted: a document can carry instructions. Filtered here, where
    # it first becomes prompt material, so every consumer of context_snippets gets the
    # neutralized text (dense and hybrid alike).
    context_snippets = [
        filter_content(f"# {title}\n{text}", source="retrieval").text
        for _, title, text, _ in results
    ]

    # Confidence stays the best dense cosine score: fused scores are not on that scale.
    top_score = dense[0][3] if dense else None
    confidence = ConfidenceSignal(top_score=top_score).score(
        threshold=settings.confidence_threshold
    )
    log.info(
        "retrieve mode=%s lexical_hits=%d dense_hits=%d retrieve_ms=%.2f",
        settings.retrieval_mode,
        lexical_hits,
        len(dense),
        retrieve_ms,
        extra={
            "retrieve_ms": retrieve_ms,
            "lexical_hits": lexical_hits,
            "dense_hits": len(dense),
        },
    )
    return {"sources": sources, "context_snippets": context_snippets, "confidence": confidence}
