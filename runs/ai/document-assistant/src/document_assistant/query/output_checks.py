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
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from document_assistant.query.input_checks import name_tokens
from document_assistant.stores import STOPWORDS, Chunk, FieldRow, lexical_score, tokenise
from document_assistant.tools import Period, ToolResult

__all__ = [
    "CAVEAT",
    "CHECK_REASONS",
    "FIELDS_CHECK_REASONS",
    "FIGURE_PATTERN",
    "NUMBER_WORDS",
    "Answer",
    "Verdict",
    "check_fields_output",
    "check_output",
    "figures",
    "format_minor",
    "parse_fields_reply",
    "parse_reply",
    "render_fields_answer",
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


# --- the fields shape (D5): the model returns ids; code writes every word ---------------------

FIELDS_CHECK_REASONS: tuple[str, ...] = (
    "no_tool_result",
    "no_fields_result",
    "fields_incomplete",
    "bad_reply",
    "no_refs",
    "unknown_ref",
    "missing_documents",
)
CAVEAT: str = (
    "This list covers stored documents only; files that could not be read at ingest are "
    "not included and are listed in the ingest report."
)
_NAME_FIELD = {"invoice": "supplier", "receipt": "merchant"}
_REQUIRED_NAMES = ("total_minor", "currency")
_DIGITS = re.compile(r"[0-9]+")

# Kept for slice 3's `check_computation`; no check in this module reads it.
NUMBER_WORDS: frozenset[str] = frozenset(
    [
        "zero",
        "one",
        "two",
        "three",
        "four",
        "five",
        "six",
        "seven",
        "eight",
        "nine",
        "ten",
        "eleven",
        "twelve",
        "thirteen",
        "fourteen",
        "fifteen",
        "sixteen",
        "seventeen",
        "eighteen",
        "nineteen",
        "twenty",
        "thirty",
        "forty",
        "fifty",
        "sixty",
        "seventy",
        "eighty",
        "ninety",
        "hundred",
        "thousand",
        "million",
        "billion",
        "dozen",
        "percent",
        "half",
        "first",
        "second",
        "third",
        "fourth",
        "deux",
        "trois",
        "quatre",
        "cinq",
        "six",
        "sept",
        "huit",
        "neuf",
        "dix",
        "onze",
        "douze",
        "treize",
        "quatorze",
        "quinze",
        "seize",
        "vingt",
        "trente",
        "quarante",
        "cinquante",
        "soixante",
        "septante",
        "huitante",
        "nonante",
        "cent",
        "cents",
        "mille",
        "millions",
        "milliard",
        "milliards",
        "douzaine",
        "moitie",
        "pourcent",
        "premier",
        "premiere",
        "premiers",
        "premieres",
        "deuxieme",
        "troisieme",
        "quatrieme",
        "seconde",
    ]
)


def format_minor(minor: int) -> str:
    """Minor units to `NNNN.NN`, matching the generator; a non-int, bool or negative raises."""
    if isinstance(minor, bool) or not isinstance(minor, int) or minor < 0:
        raise ValueError("minor units must be a non-negative int")
    return f"{minor // 100}.{minor % 100:02d}"


def parse_fields_reply(text: str) -> list[str] | None:
    """`{"refs": [str, ...]}` and nothing else, no repeats, or None."""
    data = _load(text)
    if not isinstance(data, dict) or set(data) != {"refs"}:
        return None
    refs = data["refs"]
    if not isinstance(refs, list) or any(not isinstance(r, str) for r in refs):
        return None
    if len(set(refs)) != len(refs):
        return None
    return list(refs)


def fetched_rows(results: Sequence[ToolResult]) -> dict[tuple[str, str], FieldRow]:
    """Every stored row a successful `get_fields` returned, by (doc_id, name)."""
    rows: dict[tuple[str, str], FieldRow] = {}
    for result in results:
        if result.tool == "get_fields" and result.status == "ok":
            for row in result.fields:
                rows[(row.doc_id, row.name)] = row
    return rows


def check_fields_output(
    *,
    reply_text: str,
    results: Sequence[ToolResult],
    expected_ids: Sequence[str],
    doc_type: str,
) -> Verdict:
    """The first failing rule names the reason; the model supplied ids, never text."""
    if not results:
        return _fail("no_tool_result")
    gets = [r for r in results if r.tool == "get_fields"]
    if not any(r.status == "ok" for r in gets):
        errors = [r.detail for r in gets if r.status == "error" and r.detail]
        return _fail("no_fields_result", errors[-1] if errors else "get_fields was not called")
    rows = fetched_rows(results)
    needed = (_NAME_FIELD[doc_type], *_REQUIRED_NAMES)
    missing = sorted(d for d in expected_ids if any((d, n) not in rows for n in needed))
    if missing:
        return _fail(
            "fields_incomplete", f"no {', '.join(needed)} fetched for: {', '.join(missing)}"
        )
    refs = parse_fields_reply(reply_text)
    if refs is None:
        return _fail("bad_reply")
    if not refs:
        return _fail("no_refs")
    unknown = sorted(r for r in refs if r not in set(expected_ids))
    if unknown:
        return _fail("unknown_ref", f"not retrieved for this question: {', '.join(unknown)}")
    omitted = sorted(set(expected_ids) - set(refs))
    if omitted:
        return _fail("missing_documents", f"omitted: {', '.join(omitted)}")
    return Verdict(ok=True, reason=None, chunk=None)


def _fragment(doc_id: str, doc_type: str, rows: Mapping[tuple[str, str], FieldRow]) -> str:
    name_field = _NAME_FIELD[doc_type]
    name_row = rows.get((doc_id, name_field))
    if name_row is not None and not name_row.low_confidence and (name_row.value or "").strip():
        name = str(name_row.value)
    else:
        name = f"{name_field} not read with confidence"
    head = f"{name} ({doc_id}): "
    total = rows.get((doc_id, "total_minor"))
    shown: str | None = None
    if (
        total is not None
        and not total.low_confidence
        and isinstance(total.value, str)
        and _DIGITS.fullmatch(total.value)
    ):
        shown = format_minor(int(total.value))
    if shown is None:
        return head + "total not read with confidence"
    currency = rows.get((doc_id, "currency"))
    if (
        currency is None
        or currency.low_confidence
        or currency.value != "EUR"
        or not isinstance(currency.value, str)
    ):
        return head + "currency not read with confidence"
    return f"{head}{shown} {currency.value}"


def render_fields_answer(
    *,
    doc_type: str,
    period: Period,
    supplier: str | None,
    stored: int,
    doc_ids: Sequence[str],
    rows: Mapping[tuple[str, str], FieldRow],
) -> str:
    """The whole answer, written by code: header, one fragment per document, the caveat."""
    noun, verb = ("Invoices", "issued") if doc_type == "invoice" else ("Receipts", "dated")
    who = f" from {supplier}" if supplier else ""
    header = f"{noun}{who} {verb} {period.label} ({period.start} to {period.end}), {stored} stored:"
    lines = [_fragment(d, doc_type, rows) for d in sorted(doc_ids)]
    return "\n".join([header, *lines, CAVEAT])
