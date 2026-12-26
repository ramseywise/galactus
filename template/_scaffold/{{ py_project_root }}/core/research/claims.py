"""Claim check: is each quoted span really in the text the model was shown?

What this proves: the quote, after normalisation, appears in the text shown to the model, and
the claim's numbers and words come from the sentence(s) the match touches. What it does not
prove: that the source is true, or that the claim follows from the quote (no entailment
check). A poisoned source that is quoted accurately is kept; the caller shows each kept claim
with its source id, quote and offset and never calls it verified.

Stdlib only. The name ``verify_claims`` is kept because the coverage row's evidence uses it.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from core.research.text import (
    NormText,
    content_tokens,
    normalise,
    normalise_doc,
    numbers_in,
    sentence_spans,
)

MIN_QUOTE_CHARS = 8
MIN_CONTENT_OVERLAP = 0.6


@dataclass(frozen=True)
class Claim:
    claim: str
    source_id: str
    quote: str


@dataclass(frozen=True)
class Quoted:
    """A kept claim. ``start``/``end`` are character offsets of the match in the normalised text."""

    claim: str
    source_id: str
    quote: str
    start: int
    end: int


@dataclass(frozen=True)
class Cut:
    claim: str
    reason: str


@dataclass(frozen=True)
class CheckResult:
    kept: tuple[Quoted, ...]
    cut: tuple[Cut, ...]
    abstain: bool


def _occurrences(text: str, needle: str):
    i = text.find(needle)
    while i != -1:
        yield i
        i = text.find(needle, i + 1)


def _window(doc: NormText, start: int, end: int) -> str:
    spans = [(a, b) for a, b in sentence_spans(doc) if a < end and b > start]
    if not spans:
        return ""
    return doc.text[spans[0][0] : spans[-1][1]]


def _sentence_checks(claim: Claim, window: str, question_tokens: frozenset[str]) -> str | None:
    """None when the claim passes against the matched sentence(s), else a cut reason."""
    scan = numbers_in(claim.claim)
    if scan.ambiguous:
        return "ambiguous_number"
    if not scan.values <= numbers_in(window).values:
        return "number_not_in_sentence"
    tokens = content_tokens(claim.claim)
    if not tokens and not scan.values:
        return "claim_not_in_quote"
    if tokens:
        overlap = len(tokens & content_tokens(window)) / len(tokens)
        if overlap < MIN_CONTENT_OVERLAP:
            return "claim_not_in_quote"
    if not tokens & question_tokens:
        return "no_question_overlap"
    return None


def verify_claims(claims: Sequence[Claim], shown: Mapping[str, str], question: str) -> CheckResult:
    """Keep a claim only if its quote is in ``shown[source_id]`` and it passes the sentence checks.

    ``abstain`` is true when nothing is kept.
    """
    kept: list[Quoted] = []
    cuts: list[Cut] = []
    question_tokens = content_tokens(question)
    docs: dict[str, NormText] = {}
    for c in claims:
        text = shown.get(c.source_id)
        if text is None:
            cuts.append(Cut(c.claim, "unknown_source"))
            continue
        q = normalise(c.quote)
        if len(q) < MIN_QUOTE_CHARS:
            cuts.append(Cut(c.claim, "empty_or_short_quote"))
            continue
        doc = docs.get(c.source_id)
        if doc is None:
            doc = docs[c.source_id] = normalise_doc(text)
        reason: str | None = "quote_not_in_source"
        hit: tuple[int, int] | None = None
        for start in _occurrences(doc.text, q):
            reason = _sentence_checks(c, _window(doc, start, start + len(q)), question_tokens)
            if reason is None:
                hit = (start, start + len(q))
                break
        if hit is None:
            cuts.append(Cut(c.claim, reason or "quote_not_in_source"))
            continue
        kept.append(Quoted(c.claim, c.source_id, c.quote, *hit))
    return CheckResult(tuple(kept), tuple(cuts), abstain=not kept)
