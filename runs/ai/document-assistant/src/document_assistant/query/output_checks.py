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

import structlog

from document_assistant.query.input_checks import name_tokens
from document_assistant.stores import STOPWORDS, Chunk, FieldRow, lexical_score, tokenise
from document_assistant.tools import (
    ComputeSource,
    Period,
    SheetResult,
    ToolResult,
    render_fragment,
)

__all__ = [
    "CAVEAT",
    "CHECK_REASONS",
    "COMPUTATION_PROSE_ALLOWED",
    "COMPUTATION_REASONS",
    "DERIVED_WORDS",
    "FIELDS_CHECK_REASONS",
    "FIGURE_PATTERN",
    "NUMBER_WORDS",
    "OP_WORDS",
    "ORDINAL_WORDS",
    "PERIOD_WORDS",
    "SIGN_SYMBOLS",
    "SIGN_WORDS",
    "Answer",
    "ComputationVerdict",
    "Verdict",
    "check_computation",
    "check_fields_output",
    "check_output",
    "figures",
    "format_minor",
    "parse_fields_reply",
    "parse_reply",
    "render_fields_answer",
    "scan_prose_denylists",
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

# Slice 3's `check_computation` reads it; the fields and clause checks do not.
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


# --- the computation shape (slice 3): the model writes connective words, code writes figures ----

COMPUTATION_REASONS: tuple[str, ...] = (
    "no_tool_result",
    "no_figure_result",
    "bad_reply",
    "empty_answer",
    "no_refs",
    "malformed_placeholder",
    "unknown_ref",
    "duplicate_placeholder",
    "ref_mismatch",
    "model_figure",
    "model_claim",
    "unlisted_word",
)

_PLACEHOLDER = re.compile(r"\{([^{}]*)\}")
_WORD = re.compile(r"[^\W\d_]+")
_TOKEN = re.compile(r"[^\W\d_]+|\s+|.", re.DOTALL)
_AMBIGUOUS_MONTHS = frozenset({"may", "march", "mar"})


def _words(text: str) -> frozenset[str]:
    return frozenset(text.split())


DERIVED_WORDS: frozenset[str] = (
    _words(
        "double doubled doubles twice triple tripled halve halves halved thirds fourths fifths "
        "tenths percentage fraction ratio proportion times "
        "fois tiers quart demi demie pourcentage"
    )
    - NUMBER_WORDS
)
ORDINAL_WORDS: frozenset[str] = (
    _words(
        "fifth sixth seventh eighth ninth tenth eleventh twelfth "
        "cinquieme sixieme septieme huitieme neuvieme dixieme onzieme douzieme"
    )
    - NUMBER_WORDS
)
PERIOD_WORDS: frozenset[str] = _words(
    "january february march april may june july august september october november december "
    "jan feb mar apr jun jul aug sep oct nov dec "
    "janvier fevrier mars avril mai juin juillet aout septembre octobre novembre decembre "
    "quarter quarters quarterly month months monthly year years yearly annual annually fiscal "
    "ytd trimestre trimestres trimestriel trimestrielle mois mensuel mensuelle annee annees "
    "annuel annuelle semestre exercice"
)
SIGN_WORDS: frozenset[str] = _words(
    "profit profits profitable loss losses deficit surplus gain gains positive negative "
    "increase increased decrease decreased grew fell rose dropped "
    "perte pertes benefice benefices excedent positif negatif augmentation augmente hausse "
    "baisse diminution diminue progression recul chute"
)
OP_WORDS: frozenset[str] = _words(
    "lowest highest smallest largest biggest greatest top bottom peak minimum maximum min max "
    "average mean total totals sum difference net revenue revenues cost costs result results "
    "bas haut eleve faible minimal maximal moyenne moyen totale somme nette revenu recette "
    "recettes chiffre cout couts charge charges depense depenses resultat resultats"
)
SIGN_SYMBOLS: frozenset[str] = frozenset("+-\u2010\u2011\u2012\u2013\u2014\u2212\u00b1")
COMPUTATION_PROSE_ALLOWED: frozenset[str] = _words(
    "here is are the a figure figures see and value values voici la le les valeur valeurs et voir"
)
_ALLOWED_PUNCTUATION = frozenset(".:,")


@dataclass(frozen=True)
class ComputationVerdict:
    ok: bool
    reason: str | None
    answer_text: str = ""
    source: tuple[ComputeSource, ...] = ()
    detail: str = ""


def _computation_fail(reason: str, detail: str = "") -> ComputationVerdict:
    return ComputationVerdict(ok=False, reason=reason, detail=detail)


def _fold_marks(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(c for c in decomposed if not unicodedata.combining(c))


def _denylist_hit(prose: str) -> tuple[str, str] | None:
    for char in prose:
        category = unicodedata.category(char)
        if category.startswith("N") or category == "Sc" or char == "%":
            return "model_figure", char
    plain = _fold_marks(prose)
    tokens = _WORD.findall(plain)
    for token in tokens:
        if token.casefold() in NUMBER_WORDS | DERIVED_WORDS:
            return "model_figure", token
    for char in plain:
        if char in SIGN_SYMBOLS:
            return "model_claim", char
    for token in tokens:
        word = token.casefold()
        if word in _AMBIGUOUS_MONTHS:
            if token[0].isupper():
                return "model_claim", token
        elif word in PERIOD_WORDS | ORDINAL_WORDS | SIGN_WORDS | OP_WORDS:
            return "model_claim", token
    return None


def scan_prose_denylists(prose: str) -> str | None:
    """The reason from the two denylists in order (`model_figure`, then `model_claim`), or None."""
    hit = _denylist_hit(prose)
    return hit[0] if hit else None


def _scan_allowlist(prose: str) -> str | None:
    for match in _TOKEN.finditer(_fold_marks(prose).casefold()):
        token = match.group()
        if token.isspace():
            continue
        if token[0].isalpha():
            if token not in COMPUTATION_PROSE_ALLOWED:
                return token
        elif token not in _ALLOWED_PUNCTUATION:
            return token
    return None


def _coverage_notes(result: SheetResult) -> list[str]:
    count, paths = result.coverage
    if count is None:
        return ["Coverage: ingest refusals unknown (no ingest report was supplied)."]
    stored = [p for p in paths if p in result.coverage_stored]
    plain = [p for p in paths if p not in result.coverage_stored]
    notes: list[str] = []
    if plain:
        notes.append(
            f"Coverage: {len(plain)} workbook(s) of this company were refused at ingest and "
            f"are not included: {', '.join(plain)}."
        )
    for path in stored:
        stem = path.rsplit("/", 1)[-1].rsplit(".", 1)[0]
        notes.append(
            f"Coverage: the refused copy at {path} is excluded; the stored copy of {stem} is used."
        )
    return notes


def _check_computation(reply_text: object, results: object) -> ComputationVerdict:
    if not isinstance(results, Sequence) or not results:
        return _computation_fail("no_tool_result")
    figures_by_ref = {
        r.ref: r
        for r in reversed(results)
        if r.tool == "compute" and r.status == "ok" and r.ref is not None and r.source is not None
    }
    if not figures_by_ref:
        return _computation_fail("no_figure_result")
    data = _load(reply_text) if isinstance(reply_text, str) else None
    if (
        not isinstance(data, dict)
        or not isinstance(data.get("answer"), str)
        or not isinstance(data.get("refs"), list)
        or any(not isinstance(r, str) for r in data["refs"])
    ):
        return _computation_fail("bad_reply")
    answer: str = data["answer"]
    refs: list[str] = data["refs"]
    if not answer.strip():
        return _computation_fail("empty_answer")
    captured = _PLACEHOLDER.findall(answer)
    leftover = _PLACEHOLDER.sub("", answer)
    if not refs and not captured and "{" not in leftover and "}" not in leftover:
        return _computation_fail("no_refs")
    if "{" in leftover or "}" in leftover:
        return _computation_fail("malformed_placeholder")
    unknown = [c for c in captured if c not in figures_by_ref]
    if unknown:
        return _computation_fail("unknown_ref", f"no compute result: {', '.join(unknown)}")
    repeated = sorted({c for c in captured if captured.count(c) > 1})
    if repeated:
        return _computation_fail("duplicate_placeholder", ", ".join(repeated))
    if len(set(refs)) != len(refs) or set(refs) != set(captured):
        return _computation_fail("ref_mismatch")
    found = _denylist_hit(leftover)
    if found is not None:
        return _computation_fail(found[0], found[1])
    odd = _scan_allowlist(leftover)
    if odd is not None:
        return _computation_fail("unlisted_word", odd)
    rendered = _PLACEHOLDER.sub(lambda m: render_fragment(figures_by_ref[m.group(1)]), answer)
    used = [figures_by_ref[c] for c in captured]
    notes = _coverage_notes(used[0])
    text = "\n".join([rendered, *notes])
    sources = tuple(r.source for r in used if r.source is not None)
    return ComputationVerdict(ok=True, reason=None, answer_text=text, source=sources)


def check_computation(*, reply_text: str, results: Sequence[SheetResult]) -> ComputationVerdict:
    """The first failing rule names the reason; code renders every figure. Never raises."""
    try:
        return _check_computation(reply_text, results)
    except Exception as exc:  # noqa: BLE001 — hostile input returns a verdict, never an exception
        # A fault in the check itself is logged so it is not read as the model's (review SI-002).
        structlog.get_logger(__name__).warning(
            "query.check_computation.fault", error=type(exc).__name__
        )
        return _computation_fail("bad_reply", "the reply or results could not be read")
