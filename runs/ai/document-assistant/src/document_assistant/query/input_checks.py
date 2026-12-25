"""Checks on what goes in: the caps and the supplier a question names.

Pure code, no LangGraph, no model. A supplier resolves only when a stored counterparty's full
name occurs in the question, contiguously and beside boundary words (Conflict 10 of the slice
plan); anything else abstains. There is no company-wide fallback.
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from document_assistant.config import Config
from document_assistant.stores import (
    STOPWORDS,
    STOPWORDS_EN,
    STOPWORDS_FR,
    STOPWORDS_LEGAL,
)
from document_assistant.tools import Period

__all__ = [
    "BOUNDARY_WORDS",
    "FIELDS_VOCAB",
    "LEGAL_FORM_STOPWORDS",
    "MAX_QUESTION_CHARS",
    "Caps",
    "CapsUnreadable",
    "DocTypeRefused",
    "Entities",
    "EntityUnresolved",
    "Period",
    "SupplierRefused",
    "SupplierResolution",
    "detect_doc_type",
    "detect_shape",
    "find_periods",
    "has_fields_trigger",
    "match_names",
    "name_tokens",
    "parse_period",
    "read_caps",
    "resolve",
    "resolve_supplier",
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


# --- the fields shape: routing, period, document type, supplier term --------------------------

_QUARTER_BOUNDS = {1: ("01-01", "03-31"), 2: ("04-01", "06-30"), 3: ("07-01", "09-30"),
                   4: ("10-01", "12-31")}  # fmt: skip
_PERIOD_PATTERNS: tuple[tuple[re.Pattern[str], int, int], ...] = (
    (re.compile(r"(?<!\w)(20\d\d)[- ]?q([1-4])(?!\w)"), 1, 2),
    (re.compile(r"(?<!\w)q([1-4])[- ]?(20\d\d)(?!\w)"), 2, 1),
    (re.compile(r"(?<!\w)(20\d\d)[- ]?t([1-4])(?!\w)"), 1, 2),
    (re.compile(r"(?<!\w)t([1-4])[- ]?(20\d\d)(?!\w)"), 2, 1),
    (re.compile(r"(?<!\w)([1-4])(?:er|re|e|ème|eme)\s+trimestre\s+(20\d\d)(?!\w)"), 2, 1),
)
_BARE_YEAR = re.compile(r"(?<![\d-])(?<!\d[./])20\d\d(?![\d-])(?![./]\d)")
_HOW_MUCH = re.compile(r"(?<!\w)how\s+much(?!\w)")
_COMPAR = re.compile(r"(?<!\w)compar")
_BARE_Q = re.compile(r"[qt][1-4]")

INVOICE_NOUNS = frozenset({"invoice", "invoices", "invoiced", "facture", "factures"})
RECEIPT_NOUNS = frozenset({"receipt", "receipts", "reçu", "reçus", "recu", "recus"})
_SHAPE_NOUNS = frozenset(
    {"invoice", "invoices", "receipt", "receipts", "facture", "factures", "reçu", "reçus",
     "recu", "recus"}
)  # fmt: skip
_QUARTER_WORDS = frozenset({"quarter", "trimestre"})
_PAY_WORDS = frozenset(
    {"pay", "pays", "paid", "paying", "charge", "charged", "amount", "amounts", "spent",
     "combien", "payé", "payée", "payés", "payées", "paye", "payee", "payes", "payees",
     "montant", "montants", "dépensé", "dépensée", "dépensés", "dépensées", "depense",
     "depensee", "depenses", "depensees"}
)  # fmt: skip
_BILL_WORDS = frozenset(
    {"bill", "bills", "billed", "billing", "invoiced", "charge", "charges", "cost", "costs",
     "facturé", "facturée", "facturés", "facturées", "facture", "facturee", "factures",
     "facturees", "coût", "coûts", "cout", "couts", "frais"}
)  # fmt: skip

FIELDS_VOCAB: frozenset[str] = frozenset(
    [
        "compare",
        "comparing",
        "comparison",
        "list",
        "show",
        "give",
        "how",
        "much",
        "many",
        "total",
        "totals",
        "invoice",
        "invoices",
        "invoiced",
        "receipt",
        "receipts",
        "quarter",
        "period",
        "issued",
        "dated",
        "amount",
        "amounts",
        "stored",
        "document",
        "documents",
        "per",
        "each",
        "we",
        "our",
        "us",
        "pay",
        "pays",
        "paid",
        "paying",
        "charge",
        "charged",
        "charges",
        "spent",
        "bill",
        "bills",
        "billed",
        "billing",
        "cost",
        "costs",
        "all",
        "me",
        "my",
        "i",
        "you",
        "your",
        "has",
        "have",
        "every",
        "some",
        "only",
        "also",
        "than",
        "comparez",
        "comparer",
        "comparaison",
        "listez",
        "lister",
        "montrez",
        "quelles",
        "quels",
        "quelle",
        "quel",
        "facture",
        "factures",
        "reçu",
        "reçus",
        "recu",
        "recus",
        "trimestre",
        "émises",
        "emises",
        "montant",
        "montants",
        "totaux",
        "par",
        "chaque",
        "document",
        "documents",
        "nous",
        "notre",
        "combien",
        "payé",
        "payée",
        "payés",
        "payées",
        "paye",
        "payes",
        "dépensé",
        "dépensée",
        "dépensés",
        "dépensées",
        "facturé",
        "facturée",
        "facturés",
        "facturées",
        "coût",
        "coûts",
        "frais",
        "tous",
        "toutes",
        "tout",
        "moi",
        "mon",
        "ma",
        "mes",
        "votre",
        "vos",
        "à",
    ]
)


def _norm(question: str) -> str:
    return unicodedata.normalize("NFC", question).casefold()


def _period(year: str, quarter: int) -> Period:
    start, end = _QUARTER_BOUNDS[quarter]
    return Period(label=f"{year}-Q{quarter}", start=f"{year}-{start}", end=f"{year}-{end}")


def _period_matches(folded: str) -> list[tuple[Period, int, int]]:
    found: list[tuple[Period, int, int]] = []
    for pattern, year_group, quarter_group in _PERIOD_PATTERNS:
        for match in pattern.finditer(folded):
            period = _period(match.group(year_group), int(match.group(quarter_group)))
            found.append((period, match.start(), match.end()))
    return found


def find_periods(question: str) -> list[Period]:
    """Every distinct period token of the question, in the order first met."""
    matches = sorted(_period_matches(_norm(question)), key=lambda m: m[1])
    return list(dict.fromkeys(period for period, _, _ in matches))


def parse_period(question: str) -> Period | None:
    """The one period the question names; none, or two or more distinct, is None."""
    periods = find_periods(question)
    return periods[0] if len(periods) == 1 else None


def has_fields_trigger(question: str) -> bool:
    """Whether the question carries any trigger that routes it to the fields shape."""
    text = unicodedata.normalize("NFC", question)
    folded = text.casefold()
    words = set(_WORD.findall(folded))
    return bool(
        _period_matches(folded)
        or words & (_SHAPE_NOUNS | _QUARTER_WORDS | _PAY_WORDS | _BILL_WORDS)
        or any(_BARE_Q.fullmatch(w) for w in words)
        or _COMPAR.search(folded)
        or _HOW_MUCH.search(folded)
        or _BARE_YEAR.search(text)
    )


_WORKBOOK_WORDS = frozenset(
    {"workbook", "workbooks", "spreadsheet", "spreadsheets", "tableur", "tableurs", "classeur",
     "classeurs"}
)  # fmt: skip
# Bare "sheet" is not a workbook word: "term sheet" and "balance sheet" are clause questions.
_WORKBOOK_ID = re.compile(r"-workbook-\d+")
_OPERATION_WORDS = frozenset(
    {"sum", "total", "average", "mean", "lowest", "highest", "minimum", "maximum", "difference",
     "somme", "moyenne"}
)  # fmt: skip
_COLUMN_NOUNS = frozenset(
    {"revenue", "costs", "result", "recettes", "coûts", "résultat", "couts", "resultat"}
)  # fmt: skip


# A question that names a contract part or an invoice is about that document, whatever
# operation word it carries. A missed workbook question abstains on the clause path; a stolen
# clause question would lose its quote check, so the veto errs toward the miss.
_DOCUMENT_NOUNS = frozenset(
    {"clause", "clauses", "contract", "contracts", "agreement", "agreements", "article",
     "articles", "section", "sections", "contrat", "contrats", "accord", "accords"}
)  # fmt: skip


def has_computation_trigger(question: str) -> bool:
    """Whether the question names a workbook, or an operation beside a column noun.

    The second form does not hold when the question also names a contract part, an invoice
    or a receipt; a workbook word or doc id always holds."""
    folded = _norm(question)
    words = set(_WORD.findall(folded))
    if words & _WORKBOOK_WORDS or _WORKBOOK_ID.search(folded):
        return True
    if words & (_DOCUMENT_NOUNS | INVOICE_NOUNS | RECEIPT_NOUNS):
        return False
    return bool(words & _OPERATION_WORDS and words & _COLUMN_NOUNS)


def detect_shape(question: str) -> str:
    """`computation` when a workbook trigger holds, else `fields` when any fields trigger
    holds, otherwise `clause`. The computation check comes first."""
    if has_computation_trigger(question):
        return "computation"
    return "fields" if has_fields_trigger(question) else "clause"


class DocTypeRefused(Exception):  # noqa: N818 — reads as the state, like the gateway errors
    """The question names no single document type: `reason` is the terminal reason."""

    def __init__(self, reason: str, detail: str) -> None:
        super().__init__(reason)
        self.reason = reason
        self.detail = detail


def detect_doc_type(question: str) -> str:
    """`invoice` or `receipt`: exactly one family of nouns must be present."""
    words = set(_WORD.findall(_norm(question)))
    invoices, receipts = sorted(words & INVOICE_NOUNS), sorted(words & RECEIPT_NOUNS)
    if invoices and receipts:
        raise DocTypeRefused("ambiguous_doc_type", f"both: {', '.join([*invoices, *receipts])}")
    if not invoices and not receipts:
        raise DocTypeRefused("unresolved_doc_type", "none")
    return "invoice" if invoices else "receipt"


class SupplierRefused(Exception):  # noqa: N818 — reads as the state, like the gateway errors
    def __init__(self, reason: str, detail: str) -> None:
        super().__init__(reason)
        self.reason = reason
        self.detail = detail


@dataclass(frozen=True)
class SupplierResolution:
    supplier: str | None
    expected_ids: tuple[str, ...]


def _ids_detail(ids: Sequence[str]) -> str:
    ordered = sorted(ids)
    shown = ", ".join(ordered[:20])
    return shown if len(ordered) <= 20 else f"{shown}, and {len(ordered) - 20} more"


def _question_tokens(question: str) -> list[str]:
    folded = _norm(question)
    for _, start, end in sorted(_period_matches(folded), key=lambda m: -m[1]):
        folded = folded[:start] + " " + folded[end:]
    return name_tokens(folded)


def _spans_of(q: list[str], n: list[str]) -> list[tuple[int, int]]:
    return [(i, i + len(n)) for i in range(len(q) - len(n) + 1) if q[i : i + len(n)] == n]


def match_names(question: str, names: Sequence[str]) -> list[str]:
    """The distinct matchable names whose tokens occur in the question as a contiguous run."""
    q = _question_tokens(question)
    skip = FIELDS_VOCAB | BOUNDARY_WORDS
    matched: list[str] = []
    for name in dict.fromkeys(names):
        n = name_tokens(name)
        if not n or all(t in skip for t in n):
            continue
        if _spans_of(q, n):
            matched.append(name)
    return matched


def resolve_supplier(
    question: str, names: Mapping[str, str | None], name_field: str
) -> SupplierResolution:
    """Apply the supplier-term rule to the in-period documents (`doc_id -> name or None`)."""
    q = _question_tokens(question)
    skip = FIELDS_VOCAB | BOUNDARY_WORDS
    readable = {d: n for d, n in names.items() if isinstance(n, str) and name_tokens(n)}
    unreadable = sorted(d for d in names if d not in readable)
    pool = sorted(set(readable.values()))
    token_set = {t for name in pool for t in name_tokens(name)}
    matched = match_names(question, pool)
    covered = {
        pos for name in matched for i, j in _spans_of(q, name_tokens(name)) for pos in range(i, j)
    }
    remaining = [t for pos, t in enumerate(q) if pos not in covered]
    leftover = [t for t in remaining if t not in skip]
    clash = {t for t in remaining if t in token_set}
    if clash:
        ids = [d for d, n in readable.items() if clash & set(name_tokens(n))]
        raise SupplierRefused(
            "unresolved_entity",
            "a word of the question is also a word of a stored "
            f"{name_field} name, so the question cannot be told apart from naming it: "
            f"{_ids_detail(ids)}",
        )
    if not matched and not leftover:
        return SupplierResolution(None, tuple(sorted(names)))
    if unreadable:
        raise SupplierRefused(
            "unresolved_entity",
            f"documents with no confident {name_field} name, which could be the one named: "
            f"{_ids_detail(unreadable)}",
        )
    if len(matched) >= 2:
        raise SupplierRefused("ambiguous_entity", f"matched: {', '.join(sorted(matched))}")
    if leftover:
        raise SupplierRefused("unresolved_entity", f"unmatched terms: {', '.join(leftover)}")
    (supplier,) = matched
    return SupplierResolution(
        supplier, tuple(sorted(d for d, n in readable.items() if n == supplier))
    )
