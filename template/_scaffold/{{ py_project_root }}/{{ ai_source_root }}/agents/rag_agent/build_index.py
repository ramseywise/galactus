"""Embeds the same preprocessed corpus core/pipelines/corpus/ingestion.py produces for lg_agent's
FTS index, and stores it in rag_agent's own vector store (backend chosen by
settings.vector_backend) — same source articles, two different retrieval
mechanisms side by side."""

from __future__ import annotations

import json
import logging
from pathlib import Path

from agents.rag_agent.settings import settings
from agents.rag_agent.vectorstore import get_vector_index

log = logging.getLogger(__name__)


def read_rows(jsonl_path: Path) -> list[dict]:
    """Parse the preprocessed JSONL, skipping (and counting) malformed lines."""
    rows = []
    skipped = 0
    for lineno, line in enumerate(jsonl_path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line:
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError as exc:
            skipped += 1
            log.warning("skipping malformed JSONL line %d in %s: %s", lineno, jsonl_path, exc)
    if skipped:
        log.warning(
            "skipped %d malformed line(s) while building index from %s",
            skipped,
            jsonl_path,
        )
    return rows


def build_index(jsonl_path: Path) -> int:
    """Embed the corpus. With ``settings.chunk_size > 0`` each article is split first, with the
    same ``chunk_rows`` the lexical index uses, so both indexes hold the same ids.

    The store ends up holding this corpus and nothing else: after the upsert, ids that are
    not in it are deleted, as the lexical build (a full rebuild) already does. Without that
    a change of ``chunk_size`` leaves the old ids beside the new ones, and an article
    removed from the corpus stays retrievable. New rows are written before old ones go, so
    a failed embed leaves the previous index whole; an empty corpus deletes nothing."""
    rows = read_rows(jsonl_path)
    if settings.chunk_size > 0:
        from core.retrieval.chunk import chunk_rows

        rows = chunk_rows(rows, settings.chunk_size, 0)
    index = get_vector_index()
    index.upsert([(row["id"], row["title"], row["text"]) for row in rows])
    removed = index.prune({row["id"] for row in rows})
    if removed:
        log.info("removed %d id(s) no longer in %s", removed, jsonl_path)
    return len(rows)
