"""The one read tool the model may call: `search_text`, always inside one supplier.

Layer 7. Imports `records` and `stores`; no LangGraph. The company is in the session's store
handle, never an argument (repo contract 3). The supplier is a required keyword supplied by
code, never a key of the model's arguments, and the search is restricted to it before ranking:
this module has no path that searches a whole company.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from document_assistant.stores import (
    Chunk,
    ScopedStores,
    chunk_embedding_text,
    cosine,
    embed,
    lexical_score,
    tokenise,
)

__all__ = [
    "DEFAULT_K",
    "MAX_TOOL_K",
    "SEARCH_TEXT_SCHEMA",
    "TOOL_SCHEMAS",
    "TOOL_SCHEMA_VERSION",
    "ToolResult",
    "run_tool",
]

TOOL_SCHEMA_VERSION: str = "tools-1"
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
TOOL_SCHEMAS: tuple[dict[str, Any], ...] = (SEARCH_TEXT_SCHEMA,)

_COUNTERPARTY_DETAIL = "counterparty is required: a non-blank str"
_NO_TOKENS_DETAIL = "query has no searchable tokens"


class ToolResult(BaseModel):
    """What a tool returned: chunks and their clause ids, or an error and why."""

    model_config = ConfigDict(frozen=True)

    tool: str
    status: Literal["ok", "error"]
    data: list[Chunk] = Field(default_factory=list)
    source: list[str] = Field(default_factory=list)
    detail: str = ""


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


def run_tool(
    name: str,
    arguments: Mapping[str, Any],
    stores: ScopedStores,
    *,
    counterparty: str,
) -> ToolResult:
    """Run one tool call. A bad call is an error result; an unreadable store raises."""
    if name != "search_text":
        return _error(str(name), f"unknown tool: {name!r}")
    if not isinstance(counterparty, str) or not counterparty.strip():
        return _error(name, _COUNTERPARTY_DETAIL)
    if not isinstance(arguments, Mapping):
        return _error(name, "arguments must be a mapping")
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
