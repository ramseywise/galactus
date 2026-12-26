"""Offline search over a fixture directory: no network, no spend.

Each ``*.json`` file holds ``{"id", "title", "text"}``. Search ranks by the count of distinct
query tokens found in the title and text, ties broken by id, and drops every score-0 hit.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from core.research.ports import Document, FetchFailed, Hit, OfflineCorpusError
from core.research.text import STOPWORDS, normalise

_TOKEN = re.compile(r"[^\W_]+")
SNIPPET_CHARS = 200


def _tokens(s: str) -> set[str]:
    return {t for t in _TOKEN.findall(normalise(s)) if t not in STOPWORDS}


class OfflineCorpus:
    def __init__(self, directory: str | Path):
        root = Path(directory)
        if not root.is_dir():
            raise OfflineCorpusError(f"corpus directory not found: {root}")
        self._docs: dict[str, tuple[str, str]] = {}
        for path in sorted(root.glob("*.json")):
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                doc_id, title, text = raw["id"], raw["title"], raw["text"]
                if not all(isinstance(x, str) and x for x in (doc_id, title, text)):
                    raise ValueError("id, title and text must be non-empty strings")
            except (OSError, ValueError, KeyError, TypeError) as exc:
                raise OfflineCorpusError(f"malformed fixture {path.name}: {exc}") from exc
            if doc_id in self._docs:
                raise OfflineCorpusError(f"duplicate document id {doc_id!r} in {path.name}")
            self._docs[doc_id] = (title, text)
        if not self._docs:
            raise OfflineCorpusError(f"no documents in {root}")
        self._tokens = {i: _tokens(f"{t} {x}") for i, (t, x) in self._docs.items()}

    def search(self, query: str, k: int) -> list[Hit]:
        q = _tokens(query)
        scored = [(len(q & toks), doc_id) for doc_id, toks in self._tokens.items()]
        scored = [s for s in scored if s[0] > 0]
        scored.sort(key=lambda s: (-s[0], s[1]))
        hits = []
        for _, doc_id in scored[: max(k, 0)]:
            title, text = self._docs[doc_id]
            hits.append(Hit(doc_id, title, text[:SNIPPET_CHARS]))
        return hits

    def fetch(self, doc_id: str) -> Document:
        if doc_id not in self._docs:
            raise FetchFailed(f"unknown document id {doc_id!r}")
        return Document(doc_id, self._docs[doc_id][1])
