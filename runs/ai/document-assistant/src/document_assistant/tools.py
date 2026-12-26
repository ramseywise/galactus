"""The read tools the model may call: `search_text` (always inside one supplier), and the
fields pair `find_documents` and `get_fields`.

Layer 7. Imports `records` and `stores`; no LangGraph. The company is in the session's store
handle, never an argument (repo contract 3). The supplier, the period and the document type are
keywords supplied by code, never keys of the model's arguments, and the search is restricted to
the supplier before ranking: this module has no path that searches a whole company.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import structlog
from pydantic import BaseModel, ConfigDict, Field

from document_assistant.ingest.sheets import parse_workbook
from document_assistant.stores import (
    FIELD_NAMES,
    MAX_FIELD_DOCS,
    Chunk,
    DocRef,
    FieldRow,
    ScopedSheets,
    ScopedStores,
    SheetTable,
    build_sheets,
    chunk_embedding_text,
    cosine,
    embed,
    lexical_score,
    tokenise,
)

__all__ = [
    "DEFAULT_K",
    "DETAIL_DOC_TYPE",
    "DETAIL_REPEAT",
    "FIND_DOCUMENTS_SCHEMA",
    "GET_FIELDS_SCHEMA",
    "MAX_SHEET_ROWS",
    "MAX_TOOL_K",
    "SEARCH_TEXT_SCHEMA",
    "SHEET_TOOL_SCHEMAS",
    "SHEET_TOOL_SCHEMA_VERSION",
    "TOOL_SCHEMAS",
    "TOOL_SCHEMA_VERSION",
    "ComputeSource",
    "Period",
    "SheetResult",
    "SheetToolRefused",
    "ToolResult",
    "bind_sheets",
    "mean_text",
    "new_session",
    "open_sheets",
    "parse_compute",
    "parse_table_query",
    "render_fragment",
    "run_sheet_tool",
    "run_tool",
]

TOOL_SCHEMA_VERSION: str = "tools-2"
DEFAULT_K: int = 5
MAX_TOOL_K: int = 10

SEARCH_TEXT_SCHEMA: dict[str, Any] = {
    "name": "search_text",
    "description": (
        "Search the clauses of the contract with the supplier named in the question. "
        "Returns up to k stored clauses, best match first."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "query": {"type": "string"},
            "k": {"type": "integer", "minimum": 1, "maximum": MAX_TOOL_K},
        },
        "required": ["query"],
        "additionalProperties": False,
    },
}
FIND_DOCUMENTS_SCHEMA: dict[str, Any] = {
    "name": "find_documents",
    "description": (
        "List the stored documents of the type the question is about that fall in the "
        "question's period. Returns document ids only."
    ),
    "input_schema": {
        "type": "object",
        "properties": {"doc_type": {"type": "string", "enum": ["invoice", "receipt"]}},
        "required": ["doc_type"],
        "additionalProperties": False,
    },
}
GET_FIELDS_SCHEMA: dict[str, Any] = {
    "name": "get_fields",
    "description": (
        f"Read stored fields of up to {MAX_FIELD_DOCS} documents by id. "
        "Each field is stored with a confidence."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "doc_ids": {
                "type": "array",
                "items": {"type": "string"},
                "minItems": 1,
                "maxItems": MAX_FIELD_DOCS,
            },
            "names": {
                "type": "array",
                "items": {"type": "string", "enum": list(FIELD_NAMES)},
                "minItems": 1,
            },
        },
        "required": ["doc_ids", "names"],
        "additionalProperties": False,
    },
}
TOOL_SCHEMAS: tuple[dict[str, Any], ...] = (
    SEARCH_TEXT_SCHEMA,
    FIND_DOCUMENTS_SCHEMA,
    GET_FIELDS_SCHEMA,
)
DETAIL_DOC_TYPE = "doc_type differs from the question's"
DETAIL_REPEAT = "find_documents already called"

_COUNTERPARTY_DETAIL = "counterparty is required: a non-blank str"
_NO_TOKENS_DETAIL = "query has no searchable tokens"


@dataclass(frozen=True)
class Period:
    """A quarter: its label and its inclusive ISO bounds. Set by code from the question."""

    label: str
    start: str
    end: str


class ToolResult(BaseModel):
    """What a tool returned: chunks and their clause ids, documents or fields, or an error."""

    model_config = ConfigDict(frozen=True)

    tool: str
    status: Literal["ok", "error"]
    data: list[Chunk] = Field(default_factory=list)
    source: list[str] = Field(default_factory=list)
    detail: str = ""
    documents: list[DocRef] = Field(default_factory=list)
    fields: list[FieldRow] = Field(default_factory=list)
    unplaced: list[str] = Field(default_factory=list)


def _error(name: str, detail: str) -> ToolResult:
    return ToolResult(tool=name, status="error", detail=detail)


def _search_within(stores: ScopedStores, query: str, k: int, counterparty: str) -> list[Chunk]:
    query_tokens = tokenise(query)
    query_vector = embed(query)
    ranked: list[tuple[int, float, str, Chunk]] = []
    for contract_id in stores.list_contracts():
        for chunk in stores.get_contract_chunks(contract_id):
            if chunk.counterparty != counterparty:
                continue
            text = chunk_embedding_text(chunk.counterparty, chunk.title, chunk.text)
            score = lexical_score(query_tokens, set(tokenise(text)))
            if score < 1:
                continue
            similarity = round(cosine(query_vector, embed(text)), 9)
            ranked.append((-score, -similarity, chunk.clause_id, chunk))
    ranked.sort(key=lambda item: item[:3])
    return [item[3] for item in ranked[:k]]


def _find_documents(
    arguments: Mapping[str, Any], stores: ScopedStores, period: Period | None, doc_type: str | None
) -> ToolResult:
    name = "find_documents"
    extra = sorted(str(key) for key in arguments if key != "doc_type")
    if extra:
        return _error(name, f"unexpected argument(s): {', '.join(extra)}")
    asked = arguments.get("doc_type")
    if asked not in ("invoice", "receipt"):
        return _error(name, "doc_type must be 'invoice' or 'receipt'")
    if doc_type not in ("invoice", "receipt") or not isinstance(period, Period):
        return _error(name, "period and doc_type are required, set by code")
    if asked != doc_type:
        return _error(name, DETAIL_DOC_TYPE)
    found = stores.find_documents(doc_type, period.start, period.end)
    return ToolResult(
        tool=name,
        status="ok",
        documents=list(found.in_period),
        unplaced=list(found.unplaced),
        source=[ref.doc_id for ref in found.in_period],
    )


def _get_fields(arguments: Mapping[str, Any], stores: ScopedStores) -> ToolResult:
    name = "get_fields"
    extra = sorted(str(key) for key in arguments if key not in ("doc_ids", "names"))
    if extra:
        return _error(name, f"unexpected argument(s): {', '.join(extra)}")
    ids = arguments.get("doc_ids")
    if (
        not isinstance(ids, list)
        or not 1 <= len(ids) <= MAX_FIELD_DOCS
        or any(not isinstance(i, str) or not i for i in ids)
    ):
        return _error(name, f"doc_ids must be a list of 1 to {MAX_FIELD_DOCS} strings (id limit)")
    names = arguments.get("names")
    if (
        not isinstance(names, list)
        or not names
        or any(not isinstance(n, str) or n not in FIELD_NAMES for n in names)
    ):
        return _error(name, f"names must be a non-empty list from {list(FIELD_NAMES)}")
    rows = stores.get_fields(ids, names)
    return ToolResult(tool=name, status="ok", fields=list(rows))


def run_tool(
    name: str,
    arguments: Mapping[str, Any],
    stores: ScopedStores,
    *,
    counterparty: str | None,
    period: Period | None = None,
    doc_type: str | None = None,
) -> ToolResult:
    """Run one tool call. A bad call is an error result; an unreadable store raises."""
    if name not in ("search_text", "find_documents", "get_fields"):
        return _error(str(name), f"unknown tool: {name!r}")
    if not isinstance(arguments, Mapping):
        return _error(name, "arguments must be a mapping")
    if name == "find_documents":
        return _find_documents(arguments, stores, period, doc_type)
    if name == "get_fields":
        return _get_fields(arguments, stores)
    if not isinstance(counterparty, str) or not counterparty.strip():
        return _error(name, _COUNTERPARTY_DETAIL)
    extra = sorted(str(key) for key in arguments if key not in ("query", "k"))
    if extra:
        return _error(name, f"unexpected argument(s): {', '.join(extra)}")
    query = arguments.get("query")
    if not isinstance(query, str) or not query.strip():
        return _error(name, "query must be a non-blank string")
    k = arguments.get("k", DEFAULT_K)
    if isinstance(k, bool) or not isinstance(k, int) or not 1 <= k <= MAX_TOOL_K:
        return _error(name, f"k must be an int from 1 to {MAX_TOOL_K}")
    if not tokenise(query):
        return _error(name, _NO_TOKENS_DETAIL)
    found = _search_within(stores, query, k, counterparty)
    return ToolResult(
        tool=name,
        status="ok",
        data=found,
        source=[chunk.clause_id for chunk in found],
    )


# --- sheet tools: `query_table` and `compute` over one company's validated workbooks ----------

SHEET_TOOL_SCHEMA_VERSION: str = "sheet-tools-1"
MAX_SHEET_ROWS: int = 24
AMOUNT_COLUMNS: tuple[str, ...] = ("revenue_minor", "costs_minor", "result_minor")
ALL_COLUMNS: tuple[str, ...] = ("period", *AMOUNT_COLUMNS)
COMPUTE_OPS: tuple[str, ...] = ("sum", "mean", "min", "max", "difference")
_TABLE_NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}", re.ASCII)
_PERIOD_RE = re.compile(r"[0-9]{4}-(0[1-9]|1[0-2])", re.ASCII)
_NO_TABLE_DETAIL = "no such table"
_NO_REPORT = "refused at ingest: unknown (no ingest report supplied)"

SHEET_TOOL_SCHEMAS: tuple[dict[str, Any], ...] = (
    {
        "name": "query_table",
        "description": (
            "Look at the company's workbooks. op=schema lists the tables; op=rows returns the "
            "rows of one table, optionally limited to columns and a from/to period. It shows "
            "what is stored; it never computes a figure for the answer."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "op": {"type": "string", "enum": ["schema", "rows"]},
                "table": {"type": "string"},
                "columns": {
                    "type": "array",
                    "items": {"type": "string", "enum": list(ALL_COLUMNS)},
                },
                "from": {"type": "string", "description": "YYYY-MM"},
                "to": {"type": "string", "description": "YYYY-MM"},
            },
            "required": ["op"],
            "additionalProperties": False,
        },
    },
    {
        "name": "compute",
        "description": (
            "Compute one figure from one table. The result is cited in the answer by its ref, "
            "never typed."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "op": {"type": "string", "enum": list(COMPUTE_OPS)},
                "table": {"type": "string"},
                "column": {"type": "string", "enum": list(AMOUNT_COLUMNS)},
                "column_b": {
                    "type": "string",
                    "enum": list(AMOUNT_COLUMNS),
                    "description": "difference only: column minus column_b",
                },
                "from": {"type": "string", "description": "YYYY-MM; give both or neither"},
                "to": {"type": "string", "description": "YYYY-MM; give both or neither"},
            },
            "required": ["op", "table", "column"],
            "additionalProperties": False,
        },
    },
)


class SheetToolRefused(Exception):  # noqa: N818 — reads as the state
    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(reason)
        self.reason = reason
        self.detail = detail


@dataclass(frozen=True)
class ComputeSource:
    company: str
    doc_id: str
    op: str
    columns: tuple[str, ...]
    n: int
    first: str
    last: str
    value: str
    period: str | None = None


Coverage = tuple[int | None, tuple[str, ...]]


@dataclass(frozen=True)
class SheetResult:
    tool: str
    status: Literal["ok", "error"]
    ref: str | None
    text: str
    source: ComputeSource | None = None
    detail: str = ""
    coverage: Coverage = (None, ())
    coverage_stored: tuple[str, ...] = ()


@dataclass(frozen=True)
class TableQuery:
    op: str
    table: str | None
    columns: tuple[str, ...] | None
    lo: str | None
    hi: str | None


@dataclass(frozen=True)
class ComputeQuery:
    op: str
    table: str
    column: str
    column_b: str | None
    lo: str | None
    hi: str | None


@dataclass
class _SheetMeta:
    companies: dict[str, str]
    refused: dict[str, str]
    coverage: Coverage
    coverage_stored: tuple[str, ...]
    next_ref: list[int] = field(default_factory=lambda: [1])


def _typed(arguments: object, known: Mapping[str, type | tuple[type, ...]]) -> dict[str, Any]:
    """Rule 0: a mapping with string keys whose known keys have the right type."""
    if not isinstance(arguments, Mapping) or not all(isinstance(k, str) for k in arguments):
        raise SheetToolRefused("bad_argument", "arguments must be an object with string keys")
    for key, kind in known.items():
        if key in arguments and not isinstance(arguments[key], kind):
            raise SheetToolRefused("bad_argument", f"{key} has the wrong type")
    return dict(arguments)


def _periods(args: dict[str, Any], *, both_or_neither: bool) -> tuple[str | None, str | None]:
    lo, hi = args.get("from"), args.get("to")
    for value in (lo, hi):
        if value is not None and not _PERIOD_RE.fullmatch(value):
            raise SheetToolRefused("bad_period", "periods are YYYY-MM")
    if both_or_neither and (lo is None) != (hi is None):
        raise SheetToolRefused("bad_period", "from and to are given together or not at all")
    if lo is not None and hi is not None and lo > hi:
        raise SheetToolRefused("bad_range", "from is later than to")
    return lo, hi


def _table_name(args: dict[str, Any], lookup: Callable[[str], None] | None) -> str:
    table = args["table"]
    if not _TABLE_NAME.fullmatch(table):
        raise SheetToolRefused("bad_table_name", "table is a document id")
    if lookup is not None:
        lookup(table)
    return table


def parse_table_query(
    arguments: Mapping[str, Any], lookup: Callable[[str], None] | None = None
) -> TableQuery:
    args = _typed(arguments, {"op": str, "table": str, "columns": list, "from": str, "to": str})
    cols = args.get("columns")
    if cols is not None and (
        not all(isinstance(c, str) for c in cols) or len(set(cols)) != len(cols)
    ):
        raise SheetToolRefused("bad_argument", "columns is a list of distinct strings")
    extra = set(args) - {"op", "table", "columns", "from", "to"}
    if extra:
        raise SheetToolRefused("unexpected_argument", ", ".join(sorted(extra)))
    if args.get("op") == "schema" and set(args) - {"op"}:
        raise SheetToolRefused("unexpected_argument", "schema takes only op")
    if "op" not in args:
        raise SheetToolRefused("missing_argument", "op")
    if args["op"] == "rows" and "table" not in args:
        raise SheetToolRefused("missing_argument", "table")
    if args["op"] not in ("schema", "rows"):
        raise SheetToolRefused("op_not_allowed", "op is schema or rows")
    if args["op"] == "schema":
        return TableQuery("schema", None, None, None, None)
    table = _table_name(args, lookup)
    if cols is not None:
        if any(c not in ALL_COLUMNS for c in cols):
            raise SheetToolRefused("unknown_column", "not a column of the tables")
        if not cols:
            raise SheetToolRefused("empty_columns", "columns is empty")
    lo, hi = _periods(args, both_or_neither=False)
    return TableQuery("rows", table, tuple(cols) if cols is not None else None, lo, hi)


def parse_compute(
    arguments: Mapping[str, Any], lookup: Callable[[str], None] | None = None
) -> ComputeQuery:
    args = _typed(
        arguments, {"op": str, "table": str, "column": str, "column_b": str, "from": str, "to": str}
    )
    extra = set(args) - {"op", "table", "column", "column_b", "from", "to"}
    if extra:
        raise SheetToolRefused("unexpected_argument", ", ".join(sorted(extra)))
    for key in ("op", "table", "column"):
        if key not in args:
            raise SheetToolRefused("missing_argument", key)
    if args["op"] not in COMPUTE_OPS:
        raise SheetToolRefused("op_not_allowed", "op is sum, mean, min, max or difference")
    if args["op"] == "difference" and "column_b" not in args:
        raise SheetToolRefused("missing_column_b", "difference needs column_b")
    if args["op"] != "difference" and "column_b" in args:
        raise SheetToolRefused("unexpected_column_b", "column_b is for difference only")
    table = _table_name(args, lookup)
    for key in ("column", "column_b"):
        if key in args and args[key] not in AMOUNT_COLUMNS:
            raise SheetToolRefused("unknown_column", "not an amount column")
    lo, hi = _periods(args, both_or_neither=True)
    return ComputeQuery(args["op"], table, args["column"], args.get("column_b"), lo, hi)


def _meta(sheets: ScopedSheets) -> _SheetMeta:
    meta = getattr(sheets, "_meta", None)
    if not isinstance(meta, _SheetMeta):
        raise ValueError("this handle was not opened by open_sheets")
    return meta


def open_sheets(
    stores: ScopedStores,
    *,
    refused: Mapping[str, str] | None = None,
    unread: Mapping[str, str] | None = None,
    tmp_root: Path | None = None,
) -> ScopedSheets:
    """Validate every stored workbook of the session's company, then build the read handle."""
    tables = [
        parse_workbook(source.doc_id, source.company, source.raw_text)
        for source in stores.get_workbooks()
    ]
    handle = build_sheets(tables, tmp_root=tmp_root)
    return bind_sheets(handle, tables, refused=refused, unread=unread)


def bind_sheets(
    handle: ScopedSheets,
    tables: Sequence[SheetTable],
    *,
    refused: Mapping[str, str] | None = None,
    unread: Mapping[str, str] | None = None,
) -> ScopedSheets:
    """Attach the session facts (companies, refusals, coverage) to a handle `build_sheets` made."""
    ids = {t.doc_id for t in tables}
    if unread is None:
        coverage: Coverage = (None, ())
        stored: tuple[str, ...] = ()
    else:
        paths = tuple(sorted(unread))
        coverage = (len(paths), paths)
        stored = tuple(p for p in paths if p.rsplit("/", 1)[-1].rsplit(".", 1)[0] in ids)
    handle._meta = _SheetMeta(  # type: ignore[attr-defined]
        companies={t.doc_id: t.company for t in tables},
        refused=dict(refused or {}),
        coverage=coverage,
        coverage_stored=stored,
    )
    return handle


def new_session(sheets: ScopedSheets) -> ScopedSheets:
    """A view of the same handle with its own ref counter (one per question)."""
    meta = _meta(sheets)
    view = object.__new__(ScopedSheets)
    view._run = sheets._run  # type: ignore[attr-defined]
    view._meta = _SheetMeta(  # type: ignore[attr-defined]
        meta.companies, meta.refused, meta.coverage, meta.coverage_stored
    )
    view._owner = sheets  # type: ignore[attr-defined]  # keeps the build alive
    return view


def _sheet_error(tool: str, meta: _SheetMeta | None, exc: SheetToolRefused) -> SheetResult:
    cov = meta.coverage if meta else (None, ())
    stored = meta.coverage_stored if meta else ()
    return SheetResult(tool, "error", None, exc.reason, None, exc.detail, cov, stored)


def _coverage_line(meta: _SheetMeta) -> str:
    count, paths = meta.coverage
    if count is None:
        return _NO_REPORT
    return f"refused at ingest: {count} ({', '.join(paths)})"


def _lookup(sheets: ScopedSheets, meta: _SheetMeta) -> Callable[[str], None]:
    held = {t.doc_id for t in sheets.list_tables()}

    def lookup(table: str) -> None:
        if table in held:
            return
        if table in meta.refused:
            raise SheetToolRefused(
                "unreadable_table", f"workbook unreadable at ingest: {meta.refused[table]}"
            )
        raise SheetToolRefused("unknown_table", _NO_TABLE_DETAIL)

    return lookup


def mean_text(total: int, n: int) -> str:
    """`total / n` to 2 places, half-even, by integers; the sign only if the result is nonzero."""
    quotient, remainder = divmod(abs(total) * 100, n)
    if remainder * 2 > n or (remainder * 2 == n and quotient % 2 == 1):
        quotient += 1
    text = f"{quotient // 100}.{quotient % 100:02d}"
    return f"-{text}" if total < 0 and quotient != 0 else text


def _missing_periods(lo: str, hi: str, present: set[str]) -> list[str]:
    year, month = int(lo[:4]), int(lo[5:])
    end = (int(hi[:4]), int(hi[5:]))
    missing: list[str] = []
    while (year, month) <= end:
        period = f"{year:04d}-{month:02d}"
        if period not in present:
            missing.append(period)
        month += 1
        if month == 13:
            year, month = year + 1, 1
    return missing


def _run_query(sheets: ScopedSheets, meta: _SheetMeta, arguments: Mapping[str, Any]) -> SheetResult:
    query = parse_table_query(arguments, _lookup(sheets, meta))
    if query.op == "schema":
        lines = [
            f"{t.doc_id}: {t.row_count} rows, {t.first_period} to {t.last_period}"
            for t in sheets.list_tables()
        ]
        text = "\n".join([*lines, _coverage_line(meta)])
        return SheetResult(
            "query_table", "ok", None, text, None, "", meta.coverage, meta.coverage_stored
        )
    assert query.table is not None
    rows = sheets.rows(query.table, query.lo or "0000-00", query.hi or "9999-99")
    if len(rows) > MAX_SHEET_ROWS:
        raise SheetToolRefused("too_many_rows", f"more than {MAX_SHEET_ROWS} rows")
    columns = query.columns or ALL_COLUMNS
    lines = [",".join(columns)]
    lines += [",".join(str(getattr(r, c)) for c in columns) for r in rows]
    return SheetResult(
        "query_table", "ok", None, "\n".join(lines), None, "", meta.coverage, meta.coverage_stored
    )


def _run_compute(
    sheets: ScopedSheets, meta: _SheetMeta, arguments: Mapping[str, Any]
) -> SheetResult:
    q = parse_compute(arguments, _lookup(sheets, meta))
    rows = sheets.rows(q.table, q.lo or "0000-00", q.hi or "9999-99")
    if not rows:
        raise SheetToolRefused("empty_range", "no rows in the requested range")
    if len(rows) > MAX_SHEET_ROWS:
        raise SheetToolRefused("too_many_rows", f"more than {MAX_SHEET_ROWS} rows")
    first = q.lo or rows[0].period
    last = q.hi or rows[-1].period
    gaps = _missing_periods(first, last, {r.period for r in rows})
    if gaps:
        raise SheetToolRefused(
            "gap_in_range", f"missing {len(gaps)} period(s): {', '.join(gaps[:3])}"
        )
    values = [getattr(r, q.column) for r in rows]
    period: str | None = None
    columns: tuple[str, ...] = (q.column,)
    if q.op == "sum":
        value = str(sum(values))
    elif q.op == "difference":
        assert q.column_b is not None
        columns = (q.column, q.column_b)
        value = str(sum(values) - sum(getattr(r, q.column_b) for r in rows))
    elif q.op == "mean":
        value = mean_text(sum(values), len(rows))
    else:
        best = rows[0]
        for r in rows[1:]:
            if (q.op == "min" and getattr(r, q.column) < getattr(best, q.column)) or (
                q.op == "max" and getattr(r, q.column) > getattr(best, q.column)
            ):
                best = r
        value, period = str(getattr(best, q.column)), best.period
    source = ComputeSource(
        meta.companies.get(q.table, ""),
        q.table,
        q.op,
        columns,
        len(rows),
        rows[0].period,
        rows[-1].period,
        value,
        period,
    )
    ref = f"r{meta.next_ref[0]}"
    meta.next_ref[0] += 1
    return SheetResult("compute", "ok", ref, value, source, "", meta.coverage, meta.coverage_stored)


def run_sheet_tool(name: str, arguments: Mapping[str, Any], sheets: ScopedSheets) -> SheetResult:
    """Dispatch one sheet tool call. Never raises: every refusal is an error result."""
    meta: _SheetMeta | None = None
    try:
        meta = _meta(sheets)
        if name == "query_table":
            return _run_query(sheets, meta, arguments)
        if name == "compute":
            return _run_compute(sheets, meta, arguments)
        raise SheetToolRefused("unknown_tool", "no such tool")
    except SheetToolRefused as exc:
        return _sheet_error(name if isinstance(name, str) else "", meta, exc)
    except Exception as exc:  # noqa: BLE001 — a hostile input must never escape as an exception
        # The model still gets a refusal; the cause is logged, not dropped (review SI-001).
        structlog.get_logger(__name__).warning(
            "tools.sheet_tool.fault",
            tool=name if isinstance(name, str) else "",
            error=type(exc).__name__,
        )
        return _sheet_error(
            name if isinstance(name, str) else "",
            meta,
            SheetToolRefused("bad_argument", "the arguments could not be read"),
        )


def render_fragment(result: SheetResult) -> str:
    """The only place a figure, operation, column, document or period becomes text."""
    src = result.source
    if src is None:
        raise ValueError("only a compute success has a fragment")
    column = " - ".join(src.columns)
    if src.op in ("min", "max"):
        tail = f"{src.period}, over {src.n} rows {src.first} to {src.last}"
    else:
        tail = f"{src.n} rows, {src.first} to {src.last}"
    return f"{src.value} minor units [{src.op} {column}, {src.doc_id}, {tail}]"
