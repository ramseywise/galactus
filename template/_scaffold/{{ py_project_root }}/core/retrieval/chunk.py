"""Fixed-size text chunking with overlap, at word boundaries. Pure: no index, no model.

``chunk_rows`` is the only place chunk ids are made. Every index builder that chunks calls it,
so two indexes built from one corpus carry identical ids and can be fused by id.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Any


def _check(size: int, overlap: int) -> None:
    if size <= 0:
        raise ValueError(f"size must be positive, got {size}")
    if overlap < 0:
        raise ValueError(f"overlap must not be negative, got {overlap}")
    if overlap >= size:
        raise ValueError(f"overlap ({overlap}) must be smaller than size ({size})")


def _word_start(text: str, pos: int, floor: int) -> int:
    """Move ``pos`` left to the start of the word it sits in, never at or below ``floor``."""
    while pos > floor and not text[pos - 1].isspace():
        pos -= 1
    return pos if pos > floor else -1


def chunk_text(text: str, size: int, overlap: int) -> list[str]:
    """Split ``text`` into chunks of at most ``size`` characters.

    Each chunk ends at a whitespace boundary when one exists inside the window, and each
    chunk after the first starts at a word start at least ``overlap`` characters before the
    previous chunk ended (a bound, not an exact offset). Chunks are raw slices, so every
    character of the input lies in at least one chunk. Whitespace-only chunks are dropped, and
    text no longer than ``size`` comes back as one unchanged chunk.

    >>> chunk_text("one two three four", 9, 0)
    ['one two', ' three', ' four']
    """
    _check(size, overlap)
    if not text.strip():
        return []
    length = len(text)
    if length <= size:
        return [text]
    chunks: list[str] = []
    start = 0
    while True:
        end = min(start + size, length)
        if end < length:
            cut = max((i for i in range(start + 1, end + 1) if text[i].isspace()), default=-1)
            if cut - start > overlap:
                end = cut
        piece = text[start:end]
        if piece.strip():
            chunks.append(piece)
        if end >= length:
            return chunks
        if overlap == 0:
            start = end
            continue
        wanted = end - overlap
        snapped = _word_start(text, wanted, start)
        start = snapped if snapped > start else wanted


def chunk_markdown(text: str, size: int, overlap: int) -> list[str]:
    """Split at ``#`` headings first, then apply ``chunk_text`` inside sections longer than ``size``.

    A section is a heading line and the lines under it; text before the first heading is its own
    section. Sections are stripped of surrounding blank lines.

    >>> chunk_markdown("# A\\nfirst\\n# B\\nsecond", 100, 0)
    ['# A\\nfirst', '# B\\nsecond']
    """
    _check(size, overlap)
    sections: list[list[str]] = [[]]
    for line in text.splitlines():
        if line.startswith("#") and sections[-1]:
            sections.append([])
        sections[-1].append(line)
    chunks: list[str] = []
    for lines in sections:
        section = "\n".join(lines).strip()
        if not section:
            continue
        if len(section) <= size:
            chunks.append(section)
        else:
            chunks.extend(chunk_text(section, size, overlap))
    return chunks


def chunk_rows(rows: Iterable[dict[str, Any]], size: int, overlap: int) -> list[dict[str, Any]]:
    """One row per chunk: ``id`` becomes ``<article id>#<n>`` (``n`` zero-padded to three digits).

    Title and category carry over; the chunk becomes ``text``. A row whose text yields no chunk
    is dropped. Callers that do not want chunking do not call this (``size`` 0 is rejected).

    >>> chunk_rows([{"id": "a", "title": "T", "category": "c", "text": "x y"}], 10, 0)[0]["id"]
    'a#000'
    """
    _check(size, overlap)
    out: list[dict[str, Any]] = []
    for row in rows:
        pieces: Sequence[str] = chunk_markdown(row["text"], size, overlap)
        for n, piece in enumerate(pieces):
            out.append({**row, "id": f"{row['id']}#{n:03d}", "text": piece})
    return out
