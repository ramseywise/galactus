"""Workbook validation: the pure check a workbook must pass before a tool may read it.

Pure on purpose: no database, file or csv module is imported here. `parse_workbook` turns the
stored text into a `SheetTable` or raises `SheetsUnreadable` naming one closed reason;
`refused_workbooks` and `unread_sheets` read an ingest report and say what was refused.
"""

from __future__ import annotations

import json
import re

from document_assistant.records import CompanyScope
from document_assistant.stores import SheetRow, SheetTable

_HEADER = "period,revenue_minor,costs_minor,result_minor"
_PERIOD = re.compile(r"[0-9]{4}-(0[1-9]|1[0-2])", re.ASCII)
_AMOUNT = re.compile(r"-?[0-9]+", re.ASCII)
_INT64_MIN, _INT64_MAX = -(2**63), 2**63 - 1

WHY_CODES: frozenset[str] = frozenset(
    {
        "bad_header",
        "bad_row",
        "bad_period",
        "duplicate_period",
        "non_integer",
        "out_of_range",
        "result_mismatch",
        "no_rows",
    }
)
UNREADABLE_PREFIX = "ParseError: workbook unreadable: "
_SHEET_SUFFIXES = (".csv", ".xlsx")

__all__ = [
    "UNREADABLE_PREFIX",
    "WHY_CODES",
    "ReportUnreadable",
    "SheetRow",
    "SheetTable",
    "SheetsUnreadable",
    "parse_workbook",
    "refused_workbooks",
    "unread_sheets",
]


class SheetsUnreadable(Exception):  # noqa: N818 — reads as the state
    """A workbook failed validation; `why` is one of `WHY_CODES`."""

    def __init__(self, doc_id: str, why: str) -> None:
        super().__init__(
            f"sheets unreadable: {doc_id} ({why}); re-ingest the corpus with the current ingest"
        )
        self.doc_id = doc_id
        self.why = why


class ReportUnreadable(Exception):  # noqa: N818 — reads as the state
    """The ingest report is not the JSON shape this reader needs."""


def parse_workbook(doc_id: str, company: str, raw_text: str) -> SheetTable:
    lines = raw_text.rstrip("\n").split("\n")
    if lines[0] != _HEADER:
        raise SheetsUnreadable(doc_id, "bad_header")
    if len(lines) < 2:
        raise SheetsUnreadable(doc_id, "no_rows")
    rows: list[SheetRow] = []
    seen: set[str] = set()
    for line in lines[1:]:
        cells = line.split(",")
        if len(cells) != 4:
            raise SheetsUnreadable(doc_id, "bad_row")
        if not _PERIOD.fullmatch(cells[0]):
            raise SheetsUnreadable(doc_id, "bad_period")
        if cells[0] in seen:
            raise SheetsUnreadable(doc_id, "duplicate_period")
        seen.add(cells[0])
        if not all(_AMOUNT.fullmatch(c) for c in cells[1:]):
            raise SheetsUnreadable(doc_id, "non_integer")
        try:
            revenue, costs, result = (int(c) for c in cells[1:])
        except ValueError as exc:
            # Python refuses to convert a digit string past its length limit (review CR-001).
            raise SheetsUnreadable(doc_id, "out_of_range") from exc
        if not all(_INT64_MIN <= v <= _INT64_MAX for v in (revenue, costs, result)):
            raise SheetsUnreadable(doc_id, "out_of_range")
        if result != revenue - costs:
            raise SheetsUnreadable(doc_id, "result_mismatch")
        rows.append(SheetRow(cells[0], revenue, costs, result))
    return SheetTable(doc_id, company, tuple(rows))


_ERROR_KEYS = ("path", "company", "reason", "detail")
_UNCLASSIFIED_KEYS = ("doc_id", "path", "company", "reason")


def _entries(report_text: str) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    """The report's `errors` and `unclassified` lists, every item checked or the whole refused."""
    try:
        data = json.loads(report_text)
    except (ValueError, TypeError) as exc:
        raise ReportUnreadable("report is not JSON") from exc
    if not isinstance(data, dict):
        raise ReportUnreadable("report is not an object")
    out: list[list[dict[str, str]]] = []
    for key, needed in (("errors", _ERROR_KEYS), ("unclassified", _UNCLASSIFIED_KEYS)):
        items = data.get(key)
        if not isinstance(items, list):
            raise ReportUnreadable(f"report {key} is not a list")
        for item in items:
            if not isinstance(item, dict) or not all(isinstance(item.get(k), str) for k in needed):
                raise ReportUnreadable(f"report {key} holds a malformed item")
        out.append(items)
    return out[0], out[1]


def _valid_company(name: str) -> bool:
    try:
        return CompanyScope(company=name).company == name
    except ValueError:
        return False


def refused_workbooks(report_text: str, company: str) -> dict[str, str]:
    """`{doc_id: why}` for this company's workbooks the ingest refused as unreadable."""
    errors, unclassified = _entries(report_text)
    del unclassified
    found: dict[str, str] = {}
    for item in errors:
        if item["company"] != company or item["reason"] != "unreadable":
            continue
        if not item["path"].endswith(".csv") or not item["detail"].startswith(UNREADABLE_PREFIX):
            continue
        why = item["detail"][len(UNREADABLE_PREFIX) :]
        if why not in WHY_CODES:
            continue
        found[item["path"].rsplit("/", 1)[-1][: -len(".csv")]] = why
    return found


def unread_sheets(report_text: str, company: str) -> dict[str, str]:
    """`{path: reason}` for entries that may have been this company's sheets, never read."""
    errors, unclassified = _entries(report_text)
    found: dict[str, str] = {}

    def mine(item: dict[str, str]) -> bool:
        owner = item["company"]
        return owner == company or not owner or not _valid_company(owner)

    def sheet(path: str) -> bool:
        return path.lower().endswith(_SHEET_SUFFIXES)

    for item in errors:
        if not mine(item):
            continue
        reason, path = item["reason"], item["path"]
        if not item["detail"].startswith(UNREADABLE_PREFIX):
            continue
        if reason == "unsupported" or (
            reason in ("unreadable", "invalid_name", "duplicate") and sheet(path)
        ):
            found[path] = reason
    for item in unclassified:
        if mine(item) and sheet(item["path"]):
            found[item["path"]] = item["reason"]
    return found
