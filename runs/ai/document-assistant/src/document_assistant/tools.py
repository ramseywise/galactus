"""The read tools the model may call: `search_text` (always inside one supplier), and the
fields pair `find_documents` and `get_fields`.

Layer 7. Imports `records` and `stores`; no LangGraph. The company is in the session's store
handle, never an argument (repo contract 3). The supplier, the period and the document type are
keywords supplied by code, never keys of the model's arguments, and the search is restricted to
the supplier before ranking: this module has no path that searches a whole company.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from document_assistant.stores import (
    FIELD_NAMES,
    MAX_FIELD_DOCS,
    Chunk,
    DocRef,
    FieldRow,
    ScopedStores,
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
    "MAX_TOOL_K",
    "SEARCH_TEXT_SCHEMA",
    "TOOL_SCHEMAS",
    "TOOL_SCHEMA_VERSION",
    "Period",
    "ToolResult",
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
