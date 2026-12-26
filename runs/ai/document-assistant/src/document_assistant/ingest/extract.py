"""Field extraction for invoices and receipts: pure rules, stdlib only, never raises.

Every field carries a confidence. A field that fails a format or arithmetic check, or whose label
is absent or repeated, is stored low-confidence with no value: it is never guessed (repo contract
6, a check that cannot run never widens). Confidence 0.99 means the label was found once and the
value is well-formed and (for dates and amounts) consistent. It is format evidence, not proof the
value is right: a well-formed wrong supplier name is stored at 0.99 because the extractor cannot
know. The labels are carried here as a copy of the generator's wording; a test compares them.
"""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass
from datetime import date

import structlog

__all__ = [
    "CONFIDENCE_BAR",
    "EXTRACTOR_VERSION",
    "FIELD_LABELS",
    "FieldValue",
    "extract_fields",
]

EXTRACTOR_VERSION: str = "rules-1"
CONFIDENCE_BAR: float = 0.9
_OK = 0.99
_BAD_FORMAT = 0.30
_ABSENT = 0.0

_log = structlog.get_logger(__name__)

# field name -> the labels (EN, FR) that introduce it; duplicates are removed before counting.
FIELD_LABELS: dict[str, tuple[str, ...]] = {
    "invoice_number": ("Invoice number", "Numéro de facture"),
    "supplier": ("Supplier", "Fournisseur"),
    "issue_date": ("Issue date", "Date d'émission"),
    "due_date": ("Due date", "Date d'échéance"),
    "merchant": ("Merchant", "Commerçant"),
    "date": ("Date", "Date"),
    "currency": ("Currency", "Devise"),
    "paid_by": ("Paid by", "Payé par"),
}
_FIELDS_BY_TYPE: dict[str, tuple[str, ...]] = {
    "invoice": (
        "invoice_number",
        "supplier",
        "issue_date",
        "due_date",
        "currency",
        "total_minor",
        "line_items",
    ),
    "receipt": ("merchant", "date", "currency", "paid_by", "total_minor", "line_items"),
}
# ASCII digits only: `\d` also matches other scripts' digits, and a date written in them would
# be stored as good yet never compare inside an ASCII period (review CR-002).
_TOTAL_LINE = re.compile(r"^Total: ([0-9]+)\.([0-9]{2}) EUR$")
_ISO_DATE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
_PRICE = re.compile(r"^([0-9]+)\.([0-9]{2})$")
_QUANTITY = re.compile(r"^[0-9]+$")


@dataclass(frozen=True)
class FieldValue:
    name: str
    value: str | None
    raw: str | None
    confidence: float
    low_confidence: bool
    extractor_version: str


def _good(name: str, value: str, raw: str | None = None) -> FieldValue:
    return FieldValue(name, value, value if raw is None else raw, _OK, False, EXTRACTOR_VERSION)


def _low(name: str, raw: str | None = None, confidence: float = _ABSENT) -> FieldValue:
    return FieldValue(name, None, raw, confidence, True, EXTRACTOR_VERSION)


def _valid_date(text: str) -> bool:
    if not _ISO_DATE.match(text):
        return False
    try:
        date(int(text[0:4]), int(text[5:7]), int(text[8:10]))
    except ValueError:
        return False
    return True


def _label_values(lines: list[str], name: str) -> list[str]:
    """The values after `<label>: ` for every line carrying one of the field's labels."""
    labels = set(FIELD_LABELS[name])  # deduplicated: the receipt `Date` is the same in EN and FR
    found: list[str] = []
    for line in lines:
        label, sep, value = line.partition(": ")
        if sep and label in labels:
            found.append(value)
    return found


def _single(lines: list[str], name: str) -> FieldValue:
    """A label-only field: exactly one label line with a non-empty value."""
    found = _label_values(lines, name)
    if len(found) != 1:
        return _low(name)
    value = unicodedata.normalize("NFC", found[0]).strip()
    if not value:
        return _low(name, raw=found[0], confidence=_BAD_FORMAT)
    return _good(name, value, found[0])


def _date_field(lines: list[str], name: str) -> tuple[FieldValue, str | None]:
    """The field and, when well formed, its ISO text (None otherwise)."""
    found = _label_values(lines, name)
    if len(found) != 1:
        return _low(name), None
    value = found[0]
    if not _valid_date(value):
        return _low(name, raw=value, confidence=_BAD_FORMAT), None
    return _good(name, value), value


def _parse_items(lines: list[str]) -> tuple[list[dict[str, object]] | None, str]:
    """The line items, or None when any item line is malformed or there is none."""
    items: list[dict[str, object]] = []
    for line in lines:
        if ";" not in line:
            continue
        label = line.partition(": ")[0]
        if any(label in labels for labels in FIELD_LABELS.values()):
            continue  # a header line whose value happens to hold a semicolon
        parts = [part.strip() for part in line.split(";")]
        price = _PRICE.match(parts[2]) if len(parts) == 3 else None
        if len(parts) != 3 or not parts[0] or not _QUANTITY.match(parts[1]) or price is None:
            return None, line
        items.append(
            {
                "description": parts[0],
                "quantity": int(parts[1]),
                "unit_minor": int(price.group(1)) * 100 + int(price.group(2)),
            }
        )
    if not items:
        return None, ""
    return items, ""


def _extract(doc_type: str, text: str) -> list[FieldValue]:
    normal = unicodedata.normalize("NFC", text.replace("\r\n", "\n"))
    lines = normal.rstrip("\n").split("\n")
    last = lines[-1] if len(lines) > 1 else ""
    has_total = last.startswith("Total:")
    body = lines[1:-1] if has_total else lines[1:]
    header = lines[1:]

    items, bad_line = _parse_items(body)
    if items is None:
        line_items = _low(
            "line_items", raw=bad_line or None, confidence=_BAD_FORMAT if bad_line else _ABSENT
        )
    else:
        canonical = json.dumps(items, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        line_items = _good("line_items", canonical)

    # total_minor: the last line, anchored; the item sum must agree.
    if not has_total:
        total = _low("total_minor")
        minor: int | None = None
    else:
        match = _TOTAL_LINE.match(last)
        raw_total = last[len("Total: ") :] if last.startswith("Total: ") else last
        if match is None:
            total = _low("total_minor", raw=raw_total, confidence=_BAD_FORMAT)
            minor = None
        else:
            minor = int(match.group(1)) * 100 + int(match.group(2))
            if items is None or minor != sum(
                int(i["quantity"]) * int(i["unit_minor"]) for i in items
            ):
                total = _low("total_minor", raw=raw_total, confidence=_BAD_FORMAT)
            else:
                total = _good("total_minor", str(minor), raw_total)

    # currency: EUR, and the Total line's suffix agrees.
    cur_found = _label_values(header, "currency")
    suffix = last.split()[-1] if has_total and last.split() else None
    if len(cur_found) != 1:
        currency = _low("currency")
    elif cur_found[0] == "EUR" and suffix == "EUR":
        currency = _good("currency", "EUR")
    else:
        currency = _low("currency", raw=cur_found[0], confidence=_BAD_FORMAT)

    out: dict[str, FieldValue] = {
        "total_minor": total,
        "line_items": line_items,
        "currency": currency,
    }
    if doc_type == "invoice":
        out["invoice_number"] = _single(header, "invoice_number")
        out["supplier"] = _single(header, "supplier")
        issue, issue_text = _date_field(header, "issue_date")
        due, due_text = _date_field(header, "due_date")
        if issue_text is None or due_text is None or due_text < issue_text:
            # the ordering check cannot run, or fails: neither date is trusted
            issue = _low("issue_date", raw=issue.raw, confidence=min(issue.confidence, _BAD_FORMAT))
            due = _low("due_date", raw=due.raw, confidence=min(due.confidence, _BAD_FORMAT))
        out["issue_date"], out["due_date"] = issue, due
    else:
        out["merchant"] = _single(header, "merchant")
        out["paid_by"] = _single(header, "paid_by")
        out["date"], _ = _date_field(header, "date")
    return [out[name] for name in _FIELDS_BY_TYPE[doc_type]]


def extract_fields(doc_type: str, text: str) -> list[FieldValue]:
    """The fields of an invoice or receipt, in a fixed order. Never raises."""
    names = _FIELDS_BY_TYPE.get(doc_type)
    if names is None:
        return []
    try:
        if not isinstance(text, str):
            raise TypeError("text must be a str")
        return _extract(doc_type, text)
    except Exception as exc:  # noqa: BLE001 — a check that cannot run stores nothing
        # Logged by type only (never the text): an extractor fault must not look like a document
        # with no labels (review SI-001).
        _log.warning("ingest.extract.failed", doc_type=doc_type, error=type(exc).__name__)
        return [_low(name) for name in names]
