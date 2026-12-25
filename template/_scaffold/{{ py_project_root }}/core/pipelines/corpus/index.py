from __future__ import annotations

import json
import logging
import threading
from pathlib import Path

import duckdb

from core.pipelines.corpus.models import SearchResult
from core.retrieval.chunk import chunk_rows

log = logging.getLogger(__name__)

_fts_lock = threading.Lock()
_fts_installed = False


def _load_fts(con: duckdb.DuckDBPyConnection) -> None:
    """Load the FTS extension on ``con``. ``INSTALL`` runs once per process, not per call;
    ``LOAD`` is per connection and has to stay."""
    global _fts_installed
    if not _fts_installed:
        with _fts_lock:
            if not _fts_installed:
                con.execute("INSTALL fts")
                _fts_installed = True
    con.execute("LOAD fts")


def build_index(jsonl_path: Path, db_path: str, *, chunk_size: int = 0, overlap: int = 0) -> None:
    """Build a DuckDB full-text-search index from a preprocessed JSONL corpus.

    ``db_path`` may be a filesystem path or ``:memory:``. With ``chunk_size > 0`` each article
    is split by ``core.retrieval.chunk.chunk_rows`` and every chunk is indexed under the id
    ``<article id>#<n>``; ``0`` indexes whole articles. A negative ``chunk_size``, or an
    ``overlap`` that is negative or not smaller than ``chunk_size``, raises ``ValueError``.
    """
    if chunk_size < 0:
        raise ValueError(f"chunk_size must not be negative, got {chunk_size}")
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
            "skipped %d malformed line(s) while building index from %s", skipped, jsonl_path
        )

    if chunk_size > 0:
        rows = chunk_rows(rows, chunk_size, overlap)

    with duckdb.connect(db_path) as con:
        _load_fts(con)
        con.execute("DROP TABLE IF EXISTS articles")
        con.execute(
            "CREATE TABLE articles (id VARCHAR, title VARCHAR, text VARCHAR, category VARCHAR)"
        )
        con.executemany(
            "INSERT INTO articles VALUES (?, ?, ?, ?)",
            [(row["id"], row["title"], row["text"], row["category"]) for row in rows],
        )
        con.execute("PRAGMA create_fts_index('articles', 'id', 'title', 'text', overwrite=1)")


def search(db_path: str, query: str, k: int = 5) -> list[SearchResult]:
    """BM25 search over the ``articles`` FTS index. Returns up to ``k`` results,
    best match first. Empty list if the index has no match for ``query``.

    Opens a connection per call on purpose: a connection kept open holds DuckDB's file lock,
    and `make ingest` / `make rag-ingest` from another process could then not rebuild the
    index while the service runs."""
    with duckdb.connect(db_path) as con:
        _load_fts(con)
        rows = con.execute(
            """
            SELECT id, title, text, category, score
            FROM (
                SELECT id, title, text, category, fts_main_articles.match_bm25(id, ?) AS score
                FROM articles
            )
            WHERE score IS NOT NULL
            ORDER BY score DESC
            LIMIT ?
            """,
            [query, k],
        ).fetchall()
    return [
        SearchResult(id=row[0], title=row[1], text=row[2], category=row[3], score=row[4])
        for row in rows
    ]
