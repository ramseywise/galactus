"""The graph's state and the result a run returns. No LangGraph import here.

The state has no company field (repo contract 3): the company lives in the session's store
handle. The two list fields that grow use `operator.add`, so a node returns only the new items;
LangGraph's default for a plain field is overwrite, which would drop the question from
`messages` the first time a node returned one new message.
"""

from __future__ import annotations

import operator
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from document_assistant.query.output_checks import Answer
from document_assistant.records import ToolCall
from document_assistant.tools import Period, ToolResult

__all__ = ["ComputationSource", "FieldSource", "QueryResult", "QueryState", "Source"]

Outcome = Literal["answered", "abstained", "refused"]


class Source(BaseModel):
    """Where an answer came from, computed from the matched stored chunk."""

    model_config = ConfigDict(frozen=True)

    clause_id: str
    contract_id: str
    company: str
    counterparty: str


class FieldSource(BaseModel):
    """Where one figure of a fields answer came from: a stored document and the fields read."""

    model_config = ConfigDict(frozen=True)

    doc_id: str
    company: str
    field_names: tuple[str, ...]


class ComputationSource(BaseModel):
    """Where a computed figure came from: the workbook, the operation and the rows it covered."""

    model_config = ConfigDict(frozen=True)

    company: str
    doc_id: str
    op: str
    columns: tuple[str, ...]
    n: int
    first: str
    last: str
    value: str
    period: str | None = None


class QueryResult(BaseModel):
    """What `run_query` returns. `reason` is None only when the run answered."""

    model_config = ConfigDict(frozen=True)

    outcome: Outcome
    reason: str | None
    answer: str | None = None
    quote: str | None = None
    source: list[Source] = Field(default_factory=list)
    fields_source: list[FieldSource] = Field(default_factory=list)
    computation_source: list[ComputationSource] = Field(default_factory=list)
    model_calls: int = 0
    tool_calls: int = 0
    tokens: int = 0
    detail: str = ""


class QueryState(BaseModel):
    """Graph state. Mutable; carries no company, tenant or scope."""

    question: str
    question_tokens: list[str] = Field(default_factory=list)
    started: float | None = None
    messages: Annotated[list[dict[str, Any]], operator.add] = Field(default_factory=list)
    tokens: int = 0
    model_calls: int = 0
    tool_calls: int = 0
    regenerations: int = 0
    shape: Literal["clause", "fields", "computation"] | None = None
    period: Period | None = None
    doc_type: Literal["invoice", "receipt"] | None = None
    find_done: bool = False
    expected_ids: list[str] = Field(default_factory=list)
    fields_source: list[FieldSource] = Field(default_factory=list)
    computation_source: list[ComputationSource] = Field(default_factory=list)
    sheet_results: Annotated[list[Any], operator.add] = Field(default_factory=list)
    entity: str | None = None
    topic_tokens: list[str] = Field(default_factory=list)
    pending_tool: ToolCall | None = None
    reply_text: str = ""
    results: Annotated[list[ToolResult], operator.add] = Field(default_factory=list)
    check_reason: str | None = None
    answer: Answer | None = None
    source: list[Source] = Field(default_factory=list)
    stop_kind: Literal["abstained", "refused"] | None = None
    stop_reason: str | None = None
    stop_detail: str = ""
    outcome: Outcome | None = None
