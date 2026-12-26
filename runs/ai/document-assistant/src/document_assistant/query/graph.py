"""The query graph: eight nodes, three terminal outcomes. The only module that imports LangGraph.

Code decides every stop: caps, entity resolution, the tool's supplier restriction and the output
check. The model writes content only. The company is the store handle's, never a state field
or a model argument (repo contract 3); a check that cannot run refuses (repo contract 6).
"""

from __future__ import annotations

import dataclasses
import gc
import json
import sqlite3
import time
from collections.abc import Callable
from typing import Any

import structlog
from langgraph.errors import GraphRecursionError
from langgraph.graph import END, START, StateGraph

from document_assistant import tracing
from document_assistant.config import (
    BudgetUnreadable,
    Config,
    LiveBudgetExceeded,
    LiveCallsNotApproved,
    PriceUnreadable,
    ReplyUnusable,
    UsageUnreadable,
)
from document_assistant.gateway import Gateway
from document_assistant.query.input_checks import (
    MAX_QUESTION_CHARS,
    CapsUnreadable,
    DocTypeRefused,
    EntityUnresolved,
    SupplierRefused,
    detect_doc_type,
    detect_shape,
    find_periods,
    has_fields_trigger,
    read_caps,
    resolve,
    resolve_supplier,
)
from document_assistant.query.output_checks import (
    Answer,
    check_computation,
    check_fields_output,
    check_output,
    fetched_rows,
    parse_fields_reply,
    parse_reply,
    render_fields_answer,
)
from document_assistant.query.session import SessionRefused
from document_assistant.query.state import (
    ComputationSource,
    FieldSource,
    QueryResult,
    QueryState,
    Source,
)
from document_assistant.stores import (
    MAX_FIELD_DOCS,
    ScopedStores,
    ScopeUnreadable,
    StoreUnreadable,
    tokenise,
)
from document_assistant.tools import (
    DETAIL_DOC_TYPE,
    DETAIL_REPEAT,
    FIND_DOCUMENTS_SCHEMA,
    GET_FIELDS_SCHEMA,
    SEARCH_TEXT_SCHEMA,
    SHEET_TOOL_SCHEMAS,
    TOOL_SCHEMA_VERSION,
    ScopedSheets,
    ToolResult,
    new_session,
    run_sheet_tool,
    run_tool,
)

__all__ = [
    "COMPUTATION_SYSTEM",
    "DEFAULT_RECURSION_LIMIT",
    "FIELDS_SYSTEM",
    "INDEX_VERSION",
    "MAX_REGENERATIONS",
    "NODE_NAMES",
    "PROMPT_VERSION",
    "SYSTEM_PROMPT",
    "UnsourcedAnswer",
    "abstain",
    "build_graph",
    "release_answer",
    "run_query",
]

NODE_NAMES: tuple[str, ...] = (
    "check_input",
    "understand_question",
    "resolve_entities",
    "call_model",
    "run_tools",
    "check_output",
    "release_answer",
    "abstain",
)
DEFAULT_RECURSION_LIMIT: int = 40
MAX_REGENERATIONS: int = 1
PROMPT_VERSION: str = "clause-1+fields-1+computation-1"
INDEX_VERSION: str = "hashed-1024-v1"

SYSTEM_PROMPT: str = (
    "You answer questions about one supplier's contracts. Use the search_text tool to find "
    "clauses. Then reply with JSON only, in the form "
    '{"answer": "<your answer>", "quote": "<one stored clause, copied verbatim>"}. '
    "The quote must be the exact text of one clause the tool returned. Say nothing else."
)

FIELDS_SYSTEM: str = (
    "You answer questions about one company's stored invoices or receipts, using only the "
    "tools you are given.\n"
    "Call find_documents first. Then call get_fields for the documents listed under "
    '"to mention" in its result, asking for the name field (supplier or merchant), '
    "total_minor and currency.\n"
    'Reply with JSON only: {"refs": [<document ids>]}.\n'
    'Write no prose and no other key. List each document id under "to mention" exactly '
    "once, exactly as the tool returned it. Code writes the whole answer from stored values.\n"
    'If you cannot answer from the tool results, reply with {"refs": []}.'
)
COMPUTATION_SYSTEM: str = (
    "You answer questions about one company's stored workbooks, using only the tools you are "
    "given.\n"
    "Call query_table with op=schema to see the tables, then call compute for each figure "
    "asked for (op, table, column, optionally column_b and a from/to period).\n"
    'Reply with JSON only: {"answer": "<one sentence>", "refs": ["r1"]}. Write each figure '
    "as a placeholder {r1}, {r2} in order, and list the matching refs the compute results "
    "returned. Write no figure yourself: code writes every figure from the stored values."
)
_NAME_FIELD = {"invoice": "supplier", "receipt": "merchant"}
_CLAUSE_TOOLS = (SEARCH_TEXT_SCHEMA,)
_FIELDS_TOOLS = (FIND_DOCUMENTS_SCHEMA, GET_FIELDS_SCHEMA)

_GATEWAY_REFUSALS = (
    LiveCallsNotApproved,
    BudgetUnreadable,
    LiveBudgetExceeded,
    PriceUnreadable,
    UsageUnreadable,
    ReplyUnusable,
)


class UnsourcedAnswer(Exception):  # noqa: N818 — reads as the state, like the gateway errors
    """An answer reached release with no source: defence in depth, never expected."""


def _stop(kind: str, reason: str, detail: str = "") -> dict[str, Any]:
    return {"stop_kind": kind, "stop_reason": reason, "stop_detail": detail}


def release_answer(state: QueryState) -> dict[str, Any]:
    """Mark the run answered; refuse a state that has no source."""
    sourced = {
        "fields": state.fields_source,
        "computation": state.computation_source,
    }.get(state.shape or "", state.source)
    if not sourced:
        raise UnsourcedAnswer("an answer reached release with no source")
    return {"outcome": "answered"}


def abstain(state: QueryState) -> dict[str, Any]:
    """Turn the recorded stop into the outcome; no recorded stop is a refusal."""
    if state.stop_kind is None:
        return {"outcome": "refused", "stop_kind": "refused", "stop_reason": "unknown_stop"}
    return {"outcome": state.stop_kind}


def _tool_message(result: Any) -> str:
    if result.status != "ok":
        return f"{result.tool} error: {result.detail}"
    if not result.data:
        return f"{result.tool}: no clauses found"
    lines = [f"{c.clause_id} | {c.title} | {c.text}" for c in result.data]
    return f"{result.tool} results:\n" + "\n".join(lines)


def _ids_text(ids: list[str]) -> str:
    ordered = sorted(ids)
    shown = ", ".join(ordered[:20])
    return shown if len(ordered) <= 20 else f"{shown}, and {len(ordered) - 20} more"


def _fields_message(
    result: ToolResult, call_args: Any, doc_type: str | None, mention: list[str]
) -> str:
    """Ids and short codes only: nothing stored (no name, no figure) reaches the model."""
    if result.status != "ok":
        if result.detail == DETAIL_DOC_TYPE:
            code = "doc_type"
        elif result.detail == DETAIL_REPEAT:
            code = "repeat"
        else:
            code = "args"
        return f"{result.tool} error: {code}"
    if result.tool == "find_documents":
        return "to mention: " + ", ".join(mention)
    name_field = _NAME_FIELD.get(doc_type or "", "supplier")
    by = {(r.doc_id, r.name): r for r in result.fields}
    ids = call_args.get("doc_ids", []) if isinstance(call_args, dict) else []

    def flag(doc_id: str, name: str) -> str:
        row = by.get((doc_id, name))
        return "ok" if row is not None and not row.low_confidence and row.value else "low"

    return "\n".join(
        f"{d} name:{flag(d, name_field)} total:{flag(d, 'total_minor')} "
        f"currency:{flag(d, 'currency')}"
        for d in ids
    )


def build_graph(
    config: Config,
    gateway: Gateway,
    stores: ScopedStores,
    clock: Callable[[], float] = time.monotonic,
    sheets: ScopedSheets | None = None,
) -> Any:
    """The compiled graph over one store handle (one company) and one gateway. `sheets` is the
    company's workbook handle, offered to the model only for a computation question."""
    session = new_session(sheets) if sheets is not None else None
    versions = {
        shape: tracing.TraceVersions(
            model=config.model,
            prompt=PROMPT_VERSION,
            extractor=extractor,
            index=INDEX_VERSION,
            tool_schema=TOOL_SCHEMA_VERSION,
        )
        for shape, extractor in (("clause", "none"), ("fields", "rules-1"), ("computation", "none"))
    }

    def check_input(state: QueryState) -> dict[str, Any]:
        started = clock()
        try:
            read_caps(config)
        except CapsUnreadable:
            return {"started": started, **_stop("refused", "cap_unreadable")}
        if len(state.question) > MAX_QUESTION_CHARS:
            return {"started": started, **_stop("abstained", "question_too_long")}
        return {"started": started}

    def understand_question(state: QueryState) -> dict[str, Any]:
        shape = state.shape or detect_shape(state.question)
        update: dict[str, Any] = {
            "question_tokens": tokenise(state.question),
            "messages": [{"role": "user", "content": state.question}],
            "shape": shape,
        }
        if shape == "computation":
            if session is None:
                return {**update, **_stop("refused", "scope_unreadable", "no workbook handle")}
            return update
        periods = find_periods(state.question)
        if shape == "clause":
            # Defence in depth: a clause-shaped question that carries a period or a fields
            # trigger releases no clause answer.
            if periods or has_fields_trigger(state.question):
                return {**update, **_stop("abstained", "unresolved_period", "fields trigger")}
            return update
        if len(periods) != 1:
            kind = "none" if not periods else "ambiguous"
            return {**update, **_stop("abstained", "unresolved_period", kind)}
        try:
            doc_type = detect_doc_type(state.question)
        except DocTypeRefused as refused:
            return {**update, **_stop("abstained", refused.reason, refused.detail)}
        return {**update, "period": periods[0], "doc_type": doc_type}

    def resolve_entities(state: QueryState) -> dict[str, Any]:
        if state.shape in ("fields", "computation") or state.stop_kind:
            return {}  # a stop from understand_question passes through to abstain
        if stores.count_chunks() == 0:
            return _stop("abstained", "no_documents")
        try:
            found = resolve(state.question, stores.counterparties())
        except EntityUnresolved as unresolved:
            return _stop("abstained", unresolved.reason)
        return {"entity": found.entity, "topic_tokens": list(found.topic_tokens)}

    def call_model(state: QueryState) -> dict[str, Any]:
        caps = read_caps(config)
        if clock() - (state.started or 0.0) > caps.seconds:
            return _stop("abstained", "cap_time")
        messages = list(state.messages)
        if state.shape == "fields":
            system = FIELDS_SYSTEM
            tools = [] if state.regenerations > 0 else list(_FIELDS_TOOLS)
        elif state.shape == "computation":
            system = COMPUTATION_SYSTEM
            tools = list(SHEET_TOOL_SCHEMAS)
        else:
            system = SYSTEM_PROMPT
            tools = list(_CLAUSE_TOOLS)
        complete = gateway.complete
        try:
            response = complete(messages, system=system, tools=tools)
        except _GATEWAY_REFUSALS:
            return _stop("refused", "gateway_refused")
        except Exception as error:  # noqa: BLE001 — any call failure is a named state, not a crash
            return _stop("refused", "gateway_error", type(error).__name__)
        tokens = state.tokens + response.tokens
        counted = {"tokens": tokens, "model_calls": state.model_calls + 1}
        if tokens > caps.tokens:
            return {**counted, **_stop("abstained", "cap_tokens")}
        if response.tool_call is not None and state.regenerations >= MAX_REGENERATIONS:
            return {**counted, **_stop("abstained", "regenerated_tool_request")}
        content = response.text
        if not content and response.tool_call is not None:
            call = response.tool_call
            content = f"{call.name} {json.dumps(call.arguments, sort_keys=True)}"
        return {
            **counted,
            "pending_tool": response.tool_call,
            "reply_text": response.text,
            "messages": [{"role": "assistant", "content": content}],
        }

    def run_tools(state: QueryState) -> dict[str, Any]:
        caps = read_caps(config)
        if clock() - (state.started or 0.0) > caps.seconds:
            return _stop("abstained", "cap_time")
        if state.tool_calls >= caps.calls:
            return _stop("abstained", "cap_calls")
        call = state.pending_tool
        assert call is not None  # the router sends here only with a pending call
        if state.shape == "computation":
            assert session is not None  # understand_question stops a computation run without one
            sheet_result = run_sheet_tool(call.name, call.arguments, session)
            return {
                "tool_calls": state.tool_calls + 1,
                "pending_tool": None,
                "sheet_results": [sheet_result],
                "messages": [{"role": "user", "content": sheet_result.text}],
            }
        fields = state.shape == "fields"
        offered = ("find_documents", "get_fields") if fields else ("search_text",)
        if call.name not in offered:
            result = ToolResult(
                tool=call.name, status="error", detail=f"tool not offered: {call.name}"
            )
        elif call.name == "find_documents" and state.find_done:
            result = ToolResult(tool=call.name, status="error", detail=DETAIL_REPEAT)
        else:
            try:
                result = run_tool(
                    call.name,
                    call.arguments,
                    stores,
                    counterparty=state.entity,  # type: ignore[arg-type]
                    period=state.period,
                    doc_type=state.doc_type,
                )
            except ValueError as error:
                result = ToolResult(tool=call.name, status="error", detail=str(error))
        delta: dict[str, Any] = {
            "tool_calls": state.tool_calls + 1,
            "pending_tool": None,
            "results": [result],
            "messages": [
                {
                    "role": "user",
                    "content": _fields_message(result, call.arguments, state.doc_type, [])
                    if fields
                    else _tool_message(result),
                }
            ],
        }
        if result.status == "error":
            # A failed search the model recovers from must still show in the trace.
            structlog.get_logger("document_assistant.graph").warning(
                "tool.error", node="run_tools", tool=call.name, detail=result.detail
            )
            delta["stop_detail"] = result.detail
        if fields and call.name == "find_documents" and result.status == "ok":
            delta["find_done"] = True
            delta.update(_after_find(state, result, delta))
        return delta

    def _after_find(state: QueryState, result: ToolResult, delta: dict[str, Any]) -> dict[str, Any]:
        assert state.period is not None and state.doc_type is not None
        ids = [ref.doc_id for ref in result.documents]
        if result.unplaced:
            return _stop(
                "abstained",
                "unplaced_documents",
                "documents with no confident date, which could belong to any quarter: "
                + _ids_text(result.unplaced),
            )
        if not ids:
            return _stop("abstained", "no_documents_in_period", state.period.label)
        if len(ids) > MAX_FIELD_DOCS:
            return _stop(
                "abstained",
                "too_many_documents",
                f"{len(ids)} documents in {state.period.label}; the limit is {MAX_FIELD_DOCS}",
            )
        name_field = _NAME_FIELD[state.doc_type]
        if delta["tool_calls"] >= read_caps(config).calls:
            # The name read is a tool call: it does not run past the cap (review IN-001).
            return _stop("abstained", "cap_calls")
        try:
            rows = stores.get_fields(ids, [name_field])
        except ValueError:
            return {**_stop("abstained", "unresolved_entity", "name read failed"),
                    "tool_calls": delta["tool_calls"] + 1}  # fmt: skip
        names: dict[str, str | None] = dict.fromkeys(ids)
        for row in rows:
            if not row.low_confidence and row.value:
                names[row.doc_id] = row.value
        counted = {"tool_calls": delta["tool_calls"] + 1}
        try:
            resolution = resolve_supplier(state.question, names, name_field)
        except SupplierRefused as refused:
            return {**counted, **_stop("abstained", refused.reason, refused.detail)}
        expected = sorted(resolution.expected_ids)
        return {
            **counted,
            "expected_ids": expected,
            "entity": resolution.supplier,
            "messages": [{"role": "user", "content": "to mention: " + ", ".join(expected)}],
        }

    def check_fields_node(state: QueryState) -> dict[str, Any]:
        assert state.doc_type is not None and state.period is not None
        verdict = check_fields_output(
            reply_text=state.reply_text,
            results=state.results,
            expected_ids=state.expected_ids,
            doc_type=state.doc_type,
        )
        if verdict.ok:
            refs = parse_fields_reply(state.reply_text) or []
            rows = fetched_rows(state.results)
            text = render_fields_answer(
                doc_type=state.doc_type,
                period=state.period,
                supplier=state.entity,
                stored=len(state.expected_ids),
                doc_ids=refs,
                rows=rows,
            )
            sources = [
                FieldSource(
                    doc_id=d,
                    company=next((r.company for (doc, _), r in rows.items() if doc == d), ""),
                    field_names=tuple(sorted(n for (doc, n) in rows if doc == d)),
                )
                for d in sorted(refs)
            ]
            return {
                "answer": Answer(answer=text, quote=""),
                "fields_source": sources,
                "check_reason": None,
            }
        reason = verdict.reason or "unknown_check"
        if state.regenerations < MAX_REGENERATIONS:
            return {
                "regenerations": state.regenerations + 1,
                "check_reason": reason,
                "messages": [
                    {
                        "role": "user",
                        "content": (
                            f"Your reply was rejected by the output check: {reason}. "
                            'Reply again with the JSON form only: {"refs": [...]}, '
                            "no other key."
                        ),
                    }
                ],
            }
        return _stop("abstained", reason, verdict.detail or state.stop_detail)

    def check_computation_node(state: QueryState) -> dict[str, Any]:
        """Runs once. There is no regeneration: a failed check is the end of the run."""
        verdict = check_computation(reply_text=state.reply_text, results=state.sheet_results)
        if verdict.ok:
            return {
                "answer": Answer(answer=verdict.answer_text, quote=""),
                "computation_source": [
                    ComputationSource(**dataclasses.asdict(src)) for src in verdict.source
                ],
                "check_reason": None,
            }
        reason = verdict.reason or "unknown_check"
        if reason in ("no_figure_result", "no_tool_result"):
            reason = next((r.text for r in state.sheet_results if r.status == "error"), reason)
        return _stop("abstained", reason, verdict.detail)

    def check_output_node(state: QueryState) -> dict[str, Any]:
        caps = read_caps(config)
        if clock() - (state.started or 0.0) > caps.seconds:
            return _stop("abstained", "cap_time", state.stop_detail)
        if state.shape == "fields":
            return check_fields_node(state)
        if state.shape == "computation":
            return check_computation_node(state)
        verdict = check_output(
            reply_text=state.reply_text,
            results=state.results,
            topic_tokens=state.topic_tokens,
            entity=state.entity or "",
            counterparties=stores.counterparties(),
        )
        if verdict.ok:
            parsed = parse_reply(state.reply_text)
            sources = []
            if verdict.chunk is not None:
                c = verdict.chunk
                sources = [
                    Source(
                        clause_id=c.clause_id,
                        contract_id=c.contract_id,
                        company=c.company,
                        counterparty=c.counterparty,
                    )
                ]
            return {"answer": parsed, "source": sources, "check_reason": None}
        reason = verdict.reason or "unknown_check"
        if state.regenerations < MAX_REGENERATIONS:
            return {
                "regenerations": state.regenerations + 1,
                "check_reason": reason,
                "messages": [
                    {
                        "role": "user",
                        "content": (
                            f"Your reply was rejected by the output check: {reason}. "
                            "Reply again with the JSON form only, quoting one clause verbatim."
                        ),
                    }
                ],
            }
        return _stop("abstained", reason, verdict.detail or state.stop_detail)

    def after_check_input(state: QueryState) -> str:
        return "abstain" if state.stop_kind else "understand_question"

    def after_resolve(state: QueryState) -> str:
        return "abstain" if state.stop_kind else "call_model"

    def after_call_model(state: QueryState) -> str:
        if state.stop_kind:
            return "abstain"
        return "run_tools" if state.pending_tool is not None else "check_output"

    def after_run_tools(state: QueryState) -> str:
        return "abstain" if state.stop_kind else "call_model"

    def after_check_output(state: QueryState) -> str:
        if state.stop_kind:
            return "abstain"
        return "call_model" if state.check_reason is not None else "release_answer"

    bodies: dict[str, Callable[[QueryState], dict[str, Any]]] = {
        "check_input": check_input,
        "understand_question": understand_question,
        "resolve_entities": resolve_entities,
        "call_model": call_model,
        "run_tools": run_tools,
        "check_output": check_output_node,
        "release_answer": release_answer,
        "abstain": abstain,
    }

    def traced(name: str, body: Callable[[QueryState], dict[str, Any]]) -> Any:
        def node(state: QueryState) -> dict[str, Any]:
            with tracing.span(name, versions[state.shape or "clause"]):
                return body(state)

        return node

    graph = StateGraph(QueryState)
    for name in NODE_NAMES:
        graph.add_node(name, traced(name, bodies[name]))
    graph.add_edge(START, "check_input")
    graph.add_conditional_edges(
        "check_input", after_check_input, ["understand_question", "abstain"]
    )
    graph.add_edge("understand_question", "resolve_entities")
    graph.add_conditional_edges("resolve_entities", after_resolve, ["call_model", "abstain"])
    graph.add_conditional_edges(
        "call_model", after_call_model, ["run_tools", "check_output", "abstain"]
    )
    graph.add_conditional_edges("run_tools", after_run_tools, ["call_model", "abstain"])
    graph.add_conditional_edges(
        "check_output", after_check_output, ["release_answer", "call_model", "abstain"]
    )
    graph.add_edge("release_answer", END)
    graph.add_edge("abstain", END)
    return graph.compile()


def _refused(reason: str, detail: str = "") -> QueryResult:
    return QueryResult(outcome="refused", reason=reason, detail=detail)


def _from_state(final: dict[str, Any]) -> QueryResult:
    counts = {
        "model_calls": final["model_calls"],
        "tool_calls": final["tool_calls"],
        "tokens": final["tokens"],
    }
    if final["outcome"] == "answered":
        answer = final["answer"]
        return QueryResult(
            outcome="answered",
            reason=None,
            answer=answer.answer if answer else None,
            quote=None
            if final.get("shape") in ("fields", "computation")
            else (answer.quote if answer else None),
            source=list(final["source"]),
            fields_source=list(final.get("fields_source", [])),
            computation_source=list(final.get("computation_source", [])),
            **counts,
        )
    return QueryResult(
        outcome=final["outcome"],
        reason=final["stop_reason"],
        detail=final["stop_detail"],
        **counts,
    )


def run_query(
    question: str,
    config: Config,
    gateway: Gateway,
    stores: ScopedStores,
    *,
    clock: Callable[[], float] = time.monotonic,
    recursion_limit: int = DEFAULT_RECURSION_LIMIT,
    sheets: ScopedSheets | Callable[[], ScopedSheets] | None = None,
) -> QueryResult:
    """Run one question to one of three outcomes; nothing here leaks a raw exception message.

    `sheets` is the workbook handle, or a provider that opens it on first need. A computation
    question with neither is refused as `scope_unreadable`: no check that cannot run answers."""
    if (
        isinstance(recursion_limit, bool)
        or not isinstance(recursion_limit, int)
        or recursion_limit < 1
    ):
        return _refused("cap_unreadable")
    if not isinstance(question, str):
        return QueryResult(outcome="abstained", reason="invalid_question")
    if not question.strip():
        return QueryResult(outcome="abstained", reason="empty_question")
    shape = detect_shape(question)
    handle: ScopedSheets | None = None
    if shape == "computation":
        if sheets is None:
            return _refused("scope_unreadable")
        try:
            handle = (
                sheets() if callable(sheets) and not isinstance(sheets, ScopedSheets) else sheets
            )
        except SessionRefused as refusal:
            return _refused(refusal.reason)
    graph = build_graph(config, gateway, stores, clock, handle)
    try:
        final = graph.invoke(
            QueryState(question=question, shape=shape),
            config={"recursion_limit": recursion_limit},
        )
    except GraphRecursionError:
        return _refused("recursion_limit")
    except ScopeUnreadable:
        return _refused("scope_unreadable")
    except (StoreUnreadable, sqlite3.Error):
        return _refused("store_unreadable")
    except UnsourcedAnswer:
        return _refused("unsourced_answer")
    finally:
        if callable(sheets) and handle is not None:
            del graph, handle  # the provider's build is dropped so its temp directory goes
            gc.collect()
    return _from_state(final)
