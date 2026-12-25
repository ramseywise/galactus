"""Parsing the rendered text formats. Stdlib only; field extraction is out of scope.

Each function raises `ParseError` for a shape it does not recognise, so a bad file is
reported and never stored half-read.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass


class ParseError(Exception):
    """A document does not have the shape its type requires."""


@dataclass(frozen=True)
class ParsedClause:
    clause_id: str
    title: str
    text: str
    ordinal: int  # from 1


@dataclass(frozen=True)
class ParsedContract:
    contract_id: str
    counterparty: str
    language: str  # "en" or "fr"
    clauses: tuple[ParsedClause, ...]


_TITLE_LANGUAGE = {"SERVICE AGREEMENT": "en", "CONTRAT DE PRESTATION": "fr"}
_LABELS = {"en": ("Contract", "Counterparty"), "fr": ("Contrat", "Contrepartie")}
_MARKER = re.compile(r"^\[([^\]\s]+)\] (\S.*)$")
_TOTAL = re.compile(r"^Total: \d+\.\d{2} EUR$")
_PRICE = re.compile(r"^\d+\.\d{2}$")
_QUANTITY = re.compile(r"^[0-9]+$")
_PERIOD = re.compile(r"^\d{4}-\d{2}$")
_WORKBOOK_HEADER = "period,revenue_minor,costs_minor,result_minor"


def decode_document(raw: bytes) -> str:
    """Strict UTF-8, one leading BOM stripped, CRLF to LF. Empty or NUL-bearing text refuses."""
    text = raw.decode("utf-8")  # a bad byte raises UnicodeDecodeError; the caller reports it
    if text.startswith("\ufeff"):
        text = text[1:]
    text = text.replace("\r\n", "\n")
    if not text.strip():
        raise ParseError("document is empty")
    if "\x00" in text:
        raise ParseError("document contains a NUL byte")
    return text


def _blank(line: str) -> bool:
    return not line.strip()


def parse_contract(text: str) -> ParsedContract:
    lines = text.rstrip("\n").split("\n")
    title = unicodedata.normalize("NFC", lines[0]).strip()
    language = _TITLE_LANGUAGE.get(title)
    if language is None:
        raise ParseError("not a contract")

    blank_at = next((i for i, line in enumerate(lines) if i > 0 and _blank(line)), None)
    if blank_at is None:
        raise ParseError("no blank line after the header")
    header_lines = lines[1:blank_at]
    if not header_lines:
        raise ParseError("empty header block")

    own = _LABELS[language]
    other = _LABELS["fr" if language == "en" else "en"]
    values: dict[str, list[str]] = {}
    for line in header_lines:
        label, sep, value = line.partition(": ")
        if not sep:
            raise ParseError(f"header line without a label: {line!r}")
        if label in other:
            raise ParseError(f"header label {label!r} does not agree with the title")
        values.setdefault(label, []).append(value.strip())
    for label in own:
        found = values.get(label, [])
        if len(found) != 1 or not found[0]:
            raise ParseError(f"header needs exactly one non-empty {label!r}")
    contract_id, counterparty = values[own[0]][0], values[own[1]][0]
    if not re.fullmatch(r"\S+", contract_id):
        raise ParseError("contract id contains whitespace")

    body = lines[blank_at + 1 :]
    if not body:
        raise ParseError("no clause")
    blocks: list[list[str]] = [[]]
    for line in body:
        if _blank(line):
            blocks.append([])
        else:
            blocks[-1].append(line)

    clauses: list[ParsedClause] = []
    seen: set[str] = set()
    for ordinal, block in enumerate(blocks, start=1):
        if len(block) != 2:
            raise ParseError(f"clause block {ordinal} has {len(block)} line(s), not 2")
        marker = _MARKER.match(block[0])
        if marker is None:
            raise ParseError(f"clause block {ordinal} has no marker line")
        clause_id, clause_title = marker.group(1), marker.group(2)
        if block[1].startswith("["):
            raise ParseError(f"clause {clause_id} text starts with '['")
        if not clause_id.startswith(f"{contract_id}-k"):
            raise ParseError(f"clause id {clause_id} does not belong to {contract_id}")
        if clause_id in seen:
            raise ParseError(f"duplicate clause id {clause_id}")
        seen.add(clause_id)
        clauses.append(ParsedClause(clause_id, clause_title, block[1], ordinal))
    return ParsedContract(contract_id, counterparty, language, tuple(clauses))


def check_receipt_like(text: str) -> None:
    """An invoice or receipt: a `Total:` last line and at least one `item; qty; price` line."""
    lines = text.rstrip("\n").split("\n")
    if not _TOTAL.match(lines[-1]):
        raise ParseError("last line is not a 'Total: 0.00 EUR' line")
    for line in lines:
        parts = [part.strip() for part in line.split(";")]
        if len(parts) == 3 and parts[0] and _QUANTITY.match(parts[1]) and _PRICE.match(parts[2]):
            return
    raise ParseError("no line item")


def check_workbook(text: str) -> None:
    lines = text.rstrip("\n").split("\n")
    if lines[0] != _WORKBOOK_HEADER:
        raise ParseError("wrong workbook header")
    if len(lines) < 2:
        raise ParseError("workbook has no data row")
    for line in lines[1:]:
        cells = line.split(",")
        if len(cells) != 4 or not _PERIOD.match(cells[0]):
            raise ParseError(f"bad workbook row: {line!r}")
        try:
            for cell in cells[1:]:
                int(cell)
        except ValueError as exc:
            raise ParseError(f"non-integer cell in row: {line!r}") from exc
