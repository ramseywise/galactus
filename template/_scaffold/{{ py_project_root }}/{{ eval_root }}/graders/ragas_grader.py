"""Ragas-based LLM-judge grading — faithfulness/answer-relevancy/context-precision
scores for a single (question, contexts, answer, ground_truth) row.

Needs ``ragas>=0.4.4``. ``ragas`` 0.4.3 crashed on ``import ragas`` (it imported a
``langchain_community`` submodule that no longer exists); 0.4.4 imports cleanly
(checked 2026-12-25 against ragas 0.4.4, langchain-community 0.4.2).

The judge is the project's Claude judge model. Answer relevancy also needs an
embedding model; ragas falls back to OpenAI embeddings when none is passed, which
raises without an ``OPENAI_API_KEY``. This module passes a local
sentence-transformers model instead, so the only key needed is the Anthropic one.

A metric ragas could not compute (judge output that would not parse, a model
error) comes back as ``None`` for that metric; it is never reported as 0.
"""

from __future__ import annotations

import math
import os
from typing import Any

from evals.graders.judges.base import judge_model

RAGAS_EMBEDDING_MODEL = os.environ.get("RAGAS_EMBEDDING_MODEL", "all-MiniLM-L6-v2")

METRIC_NAMES = ("faithfulness", "answer_relevancy", "context_precision")


def _local_embeddings() -> Any:
    """A LangChain ``Embeddings`` over a local sentence-transformers model."""
    from langchain_core.embeddings import Embeddings
    from sentence_transformers import SentenceTransformer

    model = SentenceTransformer(RAGAS_EMBEDDING_MODEL)

    class _LocalEmbeddings(Embeddings):
        def embed_documents(self, texts: list[str]) -> list[list[float]]:
            return model.encode(texts, normalize_embeddings=True).tolist()

        def embed_query(self, text: str) -> list[float]:
            return self.embed_documents([text])[0]

    return _LocalEmbeddings()


def _score(value: Any) -> float | None:
    """A ragas cell as a float, or ``None`` when ragas produced no score (NaN)."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(number) else number


def grade_with_ragas(
    question: str,
    contexts: list[str],
    answer: str,
    ground_truth: str,
    *,
    llm: Any | None = None,
    embeddings: Any | None = None,
) -> dict[str, float | None] | None:
    """Returns one entry per name in ``METRIC_NAMES`` (``None`` where ragas could not
    score that metric), or ``None`` if ragas or its dependencies cannot be imported.

    ``llm`` and ``embeddings`` are LangChain objects; the defaults are the Claude
    judge model and the local embedding model. Tests pass fakes.
    """
    try:
        from datasets import Dataset
        from ragas import evaluate
        from ragas.embeddings import LangchainEmbeddingsWrapper
        from ragas.llms import LangchainLLMWrapper
        from ragas.metrics import answer_relevancy, context_precision, faithfulness

        if llm is None:
            from integrations.model.gateway import get_chat_client

            llm = get_chat_client(judge_model())
        if embeddings is None:
            embeddings = _local_embeddings()
    except Exception as exc:
        print(f"Warning: ragas unavailable, skipping ragas grading for this row: {exc}")
        return None

    dataset = Dataset.from_dict(
        {
            "question": [question],
            "contexts": [contexts],
            "answer": [answer],
            "ground_truth": [ground_truth],
        }
    )
    result = evaluate(
        dataset,
        metrics=[faithfulness, answer_relevancy, context_precision],
        llm=LangchainLLMWrapper(llm),
        embeddings=LangchainEmbeddingsWrapper(embeddings),
        raise_exceptions=False,
        show_progress=False,
    )
    row = result.to_pandas().iloc[0]
    return {name: _score(row.get(name)) for name in METRIC_NAMES}
