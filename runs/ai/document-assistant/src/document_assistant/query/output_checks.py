"""The output check: code decides whether a reply is released as a sourced answer.

Pure code, no LangGraph, no model. First failing rule wins, in a fixed order (`CHECK_REASONS`).
The model's reply carries only `answer` and `quote`; the source is computed from the stored
chunk the quote equals, never taken from the model's text (repo contract 1).
"""

from __future__ import annotations

import json
import math
import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass

from document_assistant.query.input_checks import name_tokens
from document_assistant.stores import STOPWORDS, Chunk, lexical_score, tokenise
from document_assistant.tools import ToolResult

__all__ = [
    "CHECK_REASONS",
    "FIGURE_PATTERN",
    "Answer",
    "Verdict",
    "check_output",
    "figures",
    "parse_reply",
]

CHECK_REASONS: tuple[str, ...] = (
    "no_tool_result",
    "no_hits",
    "no_quote",
    "quote_not_found",
    "empty_answer",
    "unsupported_figure",
    "no_topic_evidence",
    "foreign_supplier_in_answer",
)

FIGURE_PATTERN: str = r"[€$£]?\d+(?:[.,]\d+)*(?:\s?[%€$£])?"
_FIGURE = re.compile(FIGURE_PATTERN)


def figures(text: str) -> frozenset[str]:
    """Every figure in `text` (NFC, whitespace removed); words and ISO codes are not read."""
    normal = unicodedata.normalize("NFC", text)
    return frozenset(re.sub(r"\s+", "", match) for match in _FIGURE.findall(normal))


@dataclass(frozen=True)
class Answer:
    answer: str
    quote: str


@dataclass(frozen=True)
class Verdict:
    ok: bool
    reason: str | None
    chunk: Chunk | None
    detail: str = ""


def _load(text: str) -> object:
    try:
        return json.loads(text)
    except (ValueError, TypeError):
        return None


def parse_reply(text: str) -> Answer | None:
    """`{"answer": str, "quote": str}` and nothing else, or None."""
    data = _load(text)
    if not isinstance(data, dict) or set(data) != {"answer", "quote"}:
        return None
    if not isinstance(data["answer"], str) or not isinstance(data["quote"], str):
        return None
    return Answer(answer=data["answer"], quote=data["quote"])


def _extra_keys_detail(text: str) -> str:
    data = _load(text)
    if isinstance(data, dict) and {"answer", "quote"} < set(data):
        extra = sorted(str(key) for key in set(data) - {"answer", "quote"})
        return f"reply has extra key(s): {', '.join(extra)}"
    return ""


def _fail(reason: str, detail: str = "") -> Verdict:
    return Verdict(ok=False, reason=reason, chunk=None, detail=detail)


def _topic_evidence(chunk: Chunk, topic_tokens: Sequence[str]) -> bool:
    distinct = list(dict.fromkeys(topic_tokens))
    if not distinct:
        return False  # a check that cannot run does not pass
    chunk_tokens = set(tokenise(f"{chunk.title} {chunk.text}"))
    matched = sum(1 for token in distinct if lexical_score([token], chunk_tokens) == 1)
    return matched >= math.ceil(len(distinct) / 2)


def _spans(tokens: list[str], name: list[str]) -> list[tuple[int, int]]:
    width = len(name)
    return [(i, i + width) for i in range(len(tokens) - width + 1) if tokens[i : i + width] == name]


def _foreign_supplier(answer: str, entity: str, counterparties: Sequence[str]) -> bool:
    tokens = name_tokens(answer)
    entity_name = name_tokens(entity)
    entity_spans = _spans(tokens, entity_name) if entity_name else []
    for counterparty in dict.fromkeys(counterparties):
        name = name_tokens(counterparty)
        if not name or name == entity_name or all(t in STOPWORDS for t in name):
            continue
        for start, end in _spans(tokens, name):
            if not any(s <= start and end <= f for s, f in entity_spans):
                return True
    return False


def check_output(
    *,
    reply_text: str,
    results: Sequence[ToolResult],
    topic_tokens: Sequence[str],
    entity: str,
    counterparties: Sequence[str],
) -> Verdict:
    """The first failing rule names the reason; otherwise the matched chunk is the source."""
    ok_results = [r for r in results if r.status == "ok"]
    if not ok_results:
        return _fail("no_tool_result")
    if not any(r.data for r in ok_results):
        return _fail("no_hits")
    parsed = parse_reply(reply_text)
    if parsed is None or not parsed.quote.strip():
        return _fail("no_quote", _extra_keys_detail(reply_text))
    chunk = next((c for r in ok_results for c in r.data if c.text == parsed.quote), None)
    if chunk is None:
        return _fail("quote_not_found")
    if not parsed.answer.strip():
        return _fail("empty_answer")
    if not figures(parsed.answer) <= figures(chunk.text):
        return _fail("unsupported_figure")
    if not _topic_evidence(chunk, topic_tokens):
        return _fail("no_topic_evidence")
    if _foreign_supplier(parsed.answer, entity, counterparties):
        return _fail("foreign_supplier_in_answer")
    return Verdict(ok=True, reason=None, chunk=chunk)
