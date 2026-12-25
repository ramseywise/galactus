"""The query graph: eight nodes, three terminal outcomes. The only module that imports LangGraph.

Code decides every stop: caps, entity resolution, the tool's supplier restriction and the output
check. The model writes content only. The company is the store handle's, never a state field
or a model argument (repo contract 3); a check that cannot run refuses (repo contract 6).
"""

from __future__ import annotations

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
    EntityUnresolved,
    read_caps,
    resolve,
)
from document_assistant.query.output_checks import check_output, parse_reply
from document_assistant.query.state import QueryResult, QueryState, Source
from document_assistant.stores import ScopedStores, ScopeUnreadable, StoreUnreadable, tokenise
from document_assistant.tools import TOOL_SCHEMA_VERSION, TOOL_SCHEMAS, run_tool

__all__ = [
    "DEFAULT_RECURSION_LIMIT",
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
PROMPT_VERSION: str = "clause-1"
INDEX_VERSION: str = "hashed-1024-v1"

SYSTEM_PROMPT: str = (
    "You answer questions about one supplier's contracts. Use the search_text tool to find "
    "clauses. Then reply with JSON only, in the form "
    '{"answer": "<your answer>", "quote": "<one stored clause, copied verbatim>"}. '
    "The quote must be the exact text of one clause the tool returned. Say nothing else."
)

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
    if not state.source:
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


def build_graph(
    config: Config,
    gateway: Gateway,
    stores: ScopedStores,
    clock: Callable[[], float] = time.monotonic,
) -> Any:
    """The compiled graph over one store handle (one company) and one gateway."""
    versions = tracing.TraceVersions(
        model=config.model,
        prompt=PROMPT_VERSION,
        extractor="none",
        index=INDEX_VERSION,
        tool_schema=TOOL_SCHEMA_VERSION,
    )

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
        return {
            "question_tokens": tokenise(state.question),
            "messages": [{"role": "user", "content": state.question}],
        }

    def resolve_entities(state: QueryState) -> dict[str, Any]:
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
        system = SYSTEM_PROMPT
        tools = list(TOOL_SCHEMAS)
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
        result = run_tool(call.name, call.arguments, stores, counterparty=state.entity)  # type: ignore[arg-type]
        delta: dict[str, Any] = {
            "tool_calls": state.tool_calls + 1,
            "pending_tool": None,
            "results": [result],
            "messages": [{"role": "user", "content": _tool_message(result)}],
        }
        if result.status == "error":
            # A failed search the model recovers from must still show in the trace.
            structlog.get_logger("document_assistant.graph").warning(
                "tool.error", node="run_tools", tool=call.name, detail=result.detail
            )
            delta["stop_detail"] = result.detail
        return delta

    def check_output_node(state: QueryState) -> dict[str, Any]:
        caps = read_caps(config)
        if clock() - (state.started or 0.0) > caps.seconds:
            return _stop("abstained", "cap_time", state.stop_detail)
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
            with tracing.span(name, versions):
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
            quote=answer.quote if answer else None,
            source=list(final["source"]),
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
) -> QueryResult:
    """Run one question to one of three outcomes; nothing here leaks a raw exception message."""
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
    graph = build_graph(config, gateway, stores, clock)
    try:
        final = graph.invoke(
            QueryState(question=question), config={"recursion_limit": recursion_limit}
        )
    except GraphRecursionError:
        return _refused("recursion_limit")
    except ScopeUnreadable:
        return _refused("scope_unreadable")
    except (StoreUnreadable, sqlite3.Error):
        return _refused("store_unreadable")
    except UnsourcedAnswer:
        return _refused("unsourced_answer")
    return _from_state(final)
