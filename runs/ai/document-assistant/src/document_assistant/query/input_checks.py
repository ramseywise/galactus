"""Checks on what goes in: the caps and the supplier a question names.

Pure code, no LangGraph, no model. A supplier resolves only when a stored counterparty's full
name occurs in the question, contiguously and beside boundary words (Conflict 10 of the slice
plan); anything else abstains. There is no company-wide fallback.
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass

from document_assistant.config import Config
from document_assistant.stores import (
    STOPWORDS,
    STOPWORDS_EN,
    STOPWORDS_FR,
    STOPWORDS_LEGAL,
)

__all__ = [
    "BOUNDARY_WORDS",
    "LEGAL_FORM_STOPWORDS",
    "MAX_QUESTION_CHARS",
    "Caps",
    "CapsUnreadable",
    "Entities",
    "EntityUnresolved",
    "name_tokens",
    "read_caps",
    "resolve",
]

MAX_QUESTION_CHARS: int = 2000

# Tokens of registry legal forms (AS, A/S, S.A., S.a r.l., N.V., SE, d.o.o., d.d.) that are also
# EN or FR stopwords. They are part of a name, never a boundary beside one.
LEGAL_FORM_STOPWORDS: frozenset[str] = frozenset({"a", "as", "s", "se", "l", "n", "à", "d"})
BOUNDARY_WORDS: frozenset[str] = (
    (STOPWORDS_EN | STOPWORDS_FR) - STOPWORDS_LEGAL - LEGAL_FORM_STOPWORDS
)

_POSSESSIVE = re.compile(r"(?<=[^\W_])['’]s(?![^\W_])")
_WORD = re.compile(r"[^\W_]+")


class CapsUnreadable(Exception):  # noqa: N818 — reads as the state, like the gateway errors
    """A cap is missing or not a usable number; the message names the field."""


@dataclass(frozen=True)
class Caps:
    calls: int
    tokens: int
    seconds: float


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 1


def read_caps(config: Config) -> Caps:
    """The three caps the graph enforces, or `CapsUnreadable` naming the bad field."""
    calls, tokens, seconds = config.calls_cap, config.token_cap, config.seconds_cap
    if not _whole(calls):
        raise CapsUnreadable("calls_cap")
    if not _whole(tokens):
        raise CapsUnreadable("token_cap")
    if (
        isinstance(seconds, bool)
        or not isinstance(seconds, int | float)
        or not math.isfinite(seconds)
        or seconds <= 0
    ):
        raise CapsUnreadable("seconds_cap")
    return Caps(calls=calls, tokens=tokens, seconds=float(seconds))


@dataclass(frozen=True)
class Entities:
    entity: str
    topic_tokens: tuple[str, ...]


class EntityUnresolved(Exception):  # noqa: N818 — reads as the state, like the gateway errors
    """No single supplier was named: `reason` is the terminal reason."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def name_tokens(text: str) -> list[str]:
    """The one tokeniser for names and questions: NFC, casefold, possessives deleted."""
    folded = unicodedata.normalize("NFC", text).casefold()
    return _WORD.findall(_POSSESSIVE.sub("", folded))


def _occurrences(q: list[str], name: list[str]) -> list[tuple[int, int]]:
    """Spans `[i, j)` of `name` in `q` whose neighbours (where they exist) are boundary words."""
    width = len(name)
    spans: list[tuple[int, int]] = []
    for i in range(len(q) - width + 1):
        if q[i : i + width] != name:
            continue
        j = i + width
        if i > 0 and q[i - 1] not in BOUNDARY_WORDS:
            continue
        if j < len(q) and q[j] not in BOUNDARY_WORDS:
            continue
        spans.append((i, j))
    return spans


def resolve(question: str, counterparties: Sequence[str]) -> Entities:
    """The one stored counterparty whose full name the question contains, and the topic tokens."""
    q = name_tokens(question)
    matches: dict[str, list[tuple[int, int]]] = {}
    for counterparty in dict.fromkeys(counterparties):
        name = name_tokens(counterparty)
        if not name or all(token in STOPWORDS for token in name):
            continue
        spans = _occurrences(q, name)
        if spans:
            matches[counterparty] = spans
    if not matches:
        raise EntityUnresolved("unresolved_entity")
    if len(matches) > 1:
        raise EntityUnresolved("ambiguous_entity")
    ((entity, spans),) = matches.items()
    removed = {pos for i, j in spans for pos in range(i, j)}
    topic = tuple(
        token for pos, token in enumerate(q) if pos not in removed and token not in STOPWORDS
    )
    if not topic:
        raise EntityUnresolved("no_topic")
    return Entities(entity=entity, topic_tokens=topic)
