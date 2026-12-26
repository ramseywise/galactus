"""Text helpers for the quote check: one normaliser, number scan, content tokens, sentences.

Stdlib only. ``normalise`` is used for the text shown to the model and for each quote, so a
quote matches or fails the same way on both sides.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from decimal import Decimal

_LINE_BREAKS = re.compile(r"[\r\n\v\f\x85\u2028\u2029]+")

STOPWORDS = frozenset(
    [
        "a",
        "about",
        "after",
        "all",
        "also",
        "an",
        "and",
        "any",
        "are",
        "as",
        "at",
        "be",
        "been",
        "being",
        "but",
        "by",
        "can",
        "could",
        "did",
        "do",
        "does",
        "for",
        "from",
        "had",
        "has",
        "have",
        "her",
        "him",
        "his",
        "how",
        "if",
        "in",
        "into",
        "is",
        "it",
        "its",
        "may",
        "more",
        "most",
        "not",
        "of",
        "on",
        "one",
        "or",
        "our",
        "out",
        "over",
        "she",
        "than",
        "that",
        "the",
        "their",
        "them",
        "then",
        "there",
        "these",
        "they",
        "this",
        "those",
        "to",
        "too",
        "under",
        "up",
        "was",
        "we",
        "were",
        "what",
        "when",
        "where",
        "which",
        "while",
        "who",
        "whom",
        "why",
        "will",
        "with",
        "would",
        "you",
        "your",
    ]
)


@dataclass(frozen=True)
class NormText:
    """Normalised text plus the offsets where a line break was (a sentence boundary)."""

    text: str
    breaks: frozenset[int]


def _normalise_line(line: str) -> str:
    folded = unicodedata.normalize("NFKC", line)
    folded = "".join(ch for ch in folded if unicodedata.category(ch) != "Cf")
    return " ".join(folded.casefold().split())


def normalise_doc(s: str) -> NormText:
    """NFKC, strip Cf characters, casefold, collapse whitespace; remember line breaks.

    Curly quotes and hyphens are not folded (a stated limit: an honest quote that differs
    there is cut, which fails closed).
    """
    parts: list[str] = []
    breaks: set[int] = set()
    length = 0
    for line in _LINE_BREAKS.split(s):
        norm = _normalise_line(line)
        if not norm:
            continue
        if parts:
            breaks.add(length)  # the joining space sits at this offset
            length += 1
        parts.append(norm)
        length += len(norm)
    return NormText(" ".join(parts), frozenset(breaks))


def normalise(s: str) -> str:
    return normalise_doc(s).text


def sentence_spans(doc: NormText) -> list[tuple[int, int]]:
    """Spans of sentences: split after . ! ? followed by whitespace, and at line breaks.

    A decimal point is not followed by whitespace, so it does not split. Abbreviations
    ("Dr. Smith") over-split, which can only cut more claims.
    """
    text = doc.text
    spans: list[tuple[int, int]] = []
    start = 0
    for i, ch in enumerate(text):
        if ch == " " and i > start and (i in doc.breaks or text[i - 1] in ".!?"):
            spans.append((start, i))
            start = i + 1
    if start < len(text):
        spans.append((start, len(text)))
    return spans


@dataclass(frozen=True)
class NumberScan:
    values: frozenset[Decimal]
    ambiguous: bool


_NUMBER = re.compile(r"(?<![\d.,])(?:\d{1,3}(?: \d{3}){2,}(?!\d)|\d+(?:[.,]\d+)*)")


def numbers_in(s: str) -> NumberScan:
    """Numbers in ``s`` as Decimal values, and whether any form was ambiguous.

    Thousands form: groups of exactly three digits after the first group, one separator kind,
    at least two such groups (``1,234,567``, ``1 234 567``, ``1.234.567``): the plain integer.
    A decimal is ``\\d+[.,]\\d{1,2}`` or ``\\d+\\.\\d{4,}``; a comma decimal reads with a point.
    A single separator then exactly three digits (``1,234``), a mixed form (``1.234,5``) and
    anything else unrecognised are ambiguous between US and EU readings. A trailing ``%`` and
    a ``$``, ``EUR`` or ``USD`` prefix are ignored.
    """
    values: set[Decimal] = set()
    ambiguous = False
    for m in _NUMBER.finditer(s):
        tok = m.group(0)
        if " " in tok:
            values.add(Decimal(tok.replace(" ", "")))
            continue
        seps = [c for c in tok if c in ".,"]
        if not seps:
            values.add(Decimal(tok))
        elif len(set(seps)) > 1:
            ambiguous = True
        elif len(seps) >= 2:
            groups = re.split(r"[.,]", tok)
            if 1 <= len(groups[0]) <= 3 and all(len(g) == 3 for g in groups[1:]):
                values.add(Decimal("".join(groups)))
            else:
                ambiguous = True
        else:
            sep = seps[0]
            head, tail = tok.split(sep)
            if len(tail) in (1, 2) or (sep == "." and len(tail) >= 4):
                values.add(Decimal(f"{head}.{tail}"))
            else:
                ambiguous = True
    return NumberScan(frozenset(values), ambiguous)


_WORD = re.compile(r"[^\W\d_]{3,}")


def content_tokens(s: str) -> frozenset[str]:
    """Casefolded letter words of three or more characters outside the stopword set.

    No stemming (stated limit: an honest claim in a different word form is cut).
    """
    return frozenset(w for w in _WORD.findall(normalise(s)) if w not in STOPWORDS)
