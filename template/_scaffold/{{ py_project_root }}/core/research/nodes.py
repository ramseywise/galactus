"""Node functions of the research loop, plain functions over a state dict.

``plan -> search -> read -> (search again | cite) -> cite -> verify``. Code decides when to
stop: every search and read is a step against the budget, every model call is checked before
and recorded after, and any stop is written into the state, the answer and the trace.

Stop policy:
1. A step-cap stop, or a ceiling stop while searching, goes on to cite when at least one
   document was read and one cite call is still affordable (the budget holds the cite
   reserve back from every other spend); the answer is marked partial. With no document read
   it abstains ``no_documents``; with an unaffordable cite call it abstains ``budget``.
2. A stop on unmetered or unreadable usage, a model error, ``search_unreadable`` or
   ``search_failed`` makes no cite call: it abstains, marked partial.
3. A stop raised while recording the usage of a cite reply already in hand keeps that
   reply's claims after the code check, marked partial: the spend already happened.

The answer is built by code from the kept claims, each shown with its source id, quote and
offset under a fixed label. It never calls a claim verified: the check proves the quote is in
the text shown to the model, not that the source is true or that the claim follows.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, TypedDict

from core.research.budget import BYTES_PER_TOKEN, Budget, BudgetStop
from core.research.claims import Claim, Cut, Quoted, verify_claims
from core.research.ports import (
    ModelPort,
    SearchPort,
    SearchSchemaError,
    cite_prompt,
    plan_prompt,
    prompt_bytes,
)
from core.research.sanitize import FILTERED, neutralise

LABEL = (
    "Quoted from these sources (quote found in the text shown to the model; not checked for truth)"
)
MAX_QUERIES = 3

# stops that skip the cite call, and the abstain reason each one maps to
SKIP_CITE = {
    "unmetered": "budget",
    "unreadable_usage": "budget",
    "model_error": "model_error",
    "search_unreadable": "search_unreadable",
    "search_failed": "search_failed",
}


@dataclass
class Deps:
    search: SearchPort
    model: ModelPort
    budget: Budget
    k: int = 5
    max_docs: int = 3
    use_model_planning: bool = False
    search_usd_per_call: float = 0.0
    max_chars: int = 4000


class State(TypedDict, total=False):
    question: str
    queries: list[str]
    qi: int
    hits: list[dict[str, str]]
    read: list[str]
    docs: list[str]
    read_failed: int
    shown: dict[str, str]
    packed: dict[str, str]
    claims: list[Claim]
    kept: list[Quoted]
    cut: list[Cut]
    answer: str
    partial: bool
    abstained: bool
    abstain_reason: str | None
    stop_reason: str | None
    filtered_count: int
    trace: list[dict[str, Any]]


def initial_state(question: str) -> State:
    return State(
        question=question,
        queries=[],
        qi=0,
        hits=[],
        read=[],
        docs=[],
        read_failed=0,
        shown={},
        packed={},
        claims=[],
        kept=[],
        cut=[],
        answer="",
        partial=False,
        abstained=False,
        abstain_reason=None,
        stop_reason=None,
        filtered_count=0,
        trace=[],
    )


def _trace(state: State, name: str, **args: Any) -> list[dict[str, Any]]:
    return [*state.get("trace", []), {"name": name, "args": args, "origin": "node"}]


def _stop(reason: str, *, abstain: str | None = None) -> dict[str, Any]:
    """State update for a stop. ``abstain`` is set when no cite call will follow."""
    out: dict[str, Any] = {"stop_reason": reason, "partial": True}
    mapped = abstain or SKIP_CITE.get(reason)
    if mapped:
        out["abstain_reason"] = mapped
    return out


def _halted(state: State) -> bool:
    return bool(state.get("stop_reason") or state.get("abstain_reason"))


def plan_node(deps: Deps, state: State) -> dict[str, Any]:
    question = state["question"]
    if not deps.use_model_planning:
        return {"queries": [question], "trace": _trace(state, "plan", model_call=False)}
    prompt = plan_prompt(question)
    try:
        deps.budget.before_model_call(prompt_bytes(prompt), deps.budget.max_output_tokens)
        reply = deps.model.plan(question)
    except BudgetStop as stop:
        return {
            **_stop(stop.reason, abstain="budget"),
            "trace": _trace(state, "plan", model_call=False, stopped=stop.reason),
        }
    except Exception:
        deps.budget.note_model_error()
        return {**_stop("model_error"), "trace": _trace(state, "plan", stopped="model_error")}
    try:
        deps.budget.charge_model_call(reply.usage)
    except BudgetStop as stop:
        return {
            **_stop(stop.reason, abstain="budget"),
            "trace": _trace(state, "plan", stopped=stop.reason),
        }
    if not reply.parsed:
        return {"abstain_reason": "unparseable_reply", "trace": _trace(state, "plan", parsed=False)}
    queries = [q for q in reply.value if isinstance(q, str) and q.strip()][:MAX_QUERIES]
    return {
        "queries": queries or [question],
        "trace": _trace(state, "plan", model_call=True, queries=len(queries)),
    }


def search_node(deps: Deps, state: State) -> dict[str, Any]:
    if _halted(state) or state.get("qi", 0) >= len(state.get("queries", [])):
        return {"trace": _trace(state, "search", skipped=True)}
    query = state["queries"][state["qi"]]
    try:
        deps.budget.charge_step("search")
        deps.budget.charge_search(deps.search_usd_per_call)
    except BudgetStop as stop:
        return {
            **_stop(stop.reason),
            "trace": _trace(state, "search", query=query, stopped=stop.reason),
        }
    try:
        found = deps.search.search(query, deps.k)
    except SearchSchemaError:
        return {
            **_stop("search_unreadable"),
            "trace": _trace(state, "search", query=query, stopped="search_unreadable"),
        }
    except Exception:
        return {
            **_stop("search_failed"),
            "trace": _trace(state, "search", query=query, stopped="search_failed"),
        }
    hits = list(state.get("hits", []))
    known = {h["id"] for h in hits}
    filtered = state.get("filtered_count", 0)
    ids: dict[str, str] = {}
    for hit in found:
        if hit.id in known:
            continue
        title, n1 = neutralise(hit.title, 200)
        snippet, n2 = neutralise(hit.snippet, 400)
        filtered += n1 + n2
        src = f"src-{len(hits) + 1}"
        hits.append({"src": src, "id": hit.id, "title": title, "snippet": snippet})
        ids[src] = neutralise(hit.id, 200)[0]  # the real id appears in the trace only
    update: dict[str, Any] = {"hits": hits, "qi": state["qi"] + 1, "filtered_count": filtered}
    if not hits:
        update["abstain_reason"] = "no_hits"
    update["trace"] = _trace(state, "search", query=query, found=len(found), ids=ids)
    return update


def read_node(deps: Deps, state: State) -> dict[str, Any]:
    if _halted(state):
        return {"trace": _trace(state, "read", skipped=True)}
    shown = dict(state.get("shown", {}))
    docs, read = list(state.get("docs", [])), list(state.get("read", []))
    failed, filtered = state.get("read_failed", 0), state.get("filtered_count", 0)
    partial, stop, empty = state.get("partial", False), None, 0
    for hit in state.get("hits", []):
        if len(docs) >= deps.max_docs:
            break
        if hit["src"] in read:
            continue
        try:
            deps.budget.charge_step("read")
        except BudgetStop as s:
            stop = s.reason
            break
        read.append(hit["src"])
        try:
            text = deps.search.fetch(hit["id"]).text
        except Exception:
            failed += 1
            partial = True
            continue
        clean, n = neutralise(text, deps.max_chars)
        filtered += n
        if not clean.replace(FILTERED, "").strip():
            empty += 1  # empty or fully filtered text counts as unread
            continue
        shown[hit["src"]] = clean
        docs.append(hit["src"])
    update: dict[str, Any] = {
        "shown": shown,
        "docs": docs,
        "read": read,
        "read_failed": failed,
        "filtered_count": filtered,
        "partial": partial,
    }
    if stop:
        update.update(_stop(stop))
    update["trace"] = _trace(
        state, "read", read=len(read), read_failed=failed, empty=empty, filtered_count=filtered
    )
    return update


def route_after_read(deps: Deps, state: State) -> str:
    """Search again while queries remain and nothing has stopped the run; else cite."""
    more = (
        state.get("qi", 0) < len(state.get("queries", []))
        and len(state.get("docs", [])) < deps.max_docs
    )
    return "search" if more and not _halted(state) else "cite"


def _pack(
    question: str, shown: dict[str, str], docs: list[str], max_bytes: int
) -> tuple[list[tuple[str, str]], int]:
    packed: list[tuple[str, str]] = []
    for src in docs:
        candidate = [*packed, (src, shown[src])]
        if prompt_bytes(cite_prompt(question, candidate)) > max_bytes:
            break
        packed = candidate
    return packed, len(docs) - len(packed)


def cite_node(deps: Deps, state: State) -> dict[str, Any]:
    question = state["question"]
    if state.get("abstain_reason"):
        return {"trace": _trace(state, "cite", model_call=False)}
    if not state.get("shown"):
        every_failed = state.get("read_failed", 0) > 0 and state.get("read_failed", 0) == len(
            state.get("read", [])
        )
        reason = "read_failed" if every_failed else "no_documents"
        return {
            "abstain_reason": reason,
            "partial": state.get("partial", False) or bool(state.get("stop_reason")),
            "trace": _trace(state, "cite", model_call=False, abstain=reason),
        }
    max_bytes = deps.budget.max_input_tokens * BYTES_PER_TOKEN
    pairs, dropped = _pack(question, state["shown"], state["docs"], max_bytes)
    packed = dict(pairs)
    base = {"packed": packed}
    if not pairs:
        return {
            **base,
            "abstain_reason": "budget",
            "partial": True,
            "trace": _trace(state, "cite", model_call=False, dropped=dropped, abstain="budget"),
        }
    try:
        deps.budget.before_model_call(
            prompt_bytes(cite_prompt(question, pairs)), deps.budget.max_output_tokens, is_cite=True
        )
    except BudgetStop as stop:
        return {
            **base,
            **_stop(stop.reason, abstain="budget"),
            "trace": _trace(state, "cite", model_call=False, dropped=dropped, stopped=stop.reason),
        }
    try:
        reply = deps.model.cite(question, pairs)
    except Exception:
        deps.budget.note_model_error()
        return {
            **base,
            **_stop("model_error"),
            "trace": _trace(state, "cite", dropped=dropped, stopped="model_error"),
        }
    update: dict[str, Any] = dict(base)
    stop_note = None
    try:
        deps.budget.charge_model_call(reply.usage)
    except BudgetStop as stop:  # the spend happened and the reply is in hand: keep its claims
        update.update({"stop_reason": stop.reason, "partial": True})
        stop_note = stop.reason
    if not reply.parsed:
        update["abstain_reason"] = "unparseable_reply"
    else:
        update["claims"] = list(reply.value)
    update["trace"] = _trace(
        state, "cite", model_call=True, packed=len(pairs), dropped=dropped, stopped=stop_note
    )
    return update


def _render(
    state: State, kept: list[Quoted], abstain: str | None, partial: bool, stop: str | None
) -> str:
    lines: list[str] = []
    if kept:
        lines.append(f"{LABEL}:")
        for q in kept:
            lines.append(f'- {q.claim} [{q.source_id}] "{q.quote}" (offset {q.start}-{q.end})')
    else:
        lines.append(f"No answer: abstained ({abstain}).")
    lines.append(f"partial={partial} stop_reason={stop} abstain_reason={abstain}")
    return "\n".join(lines)


def verify_node(deps: Deps, state: State) -> dict[str, Any]:
    abstain = state.get("abstain_reason")
    kept: list[Quoted] = []
    cut: list[Cut] = []
    if not abstain:
        result = verify_claims(state.get("claims", []), state.get("packed", {}), state["question"])
        kept, cut = list(result.kept), list(result.cut)
        if result.abstain:
            abstain = "all_cut"
    partial, stop = state.get("partial", False), state.get("stop_reason")
    return {
        "kept": kept,
        "cut": cut,
        "abstain_reason": abstain,
        "abstained": bool(abstain) and not kept,
        "answer": _render(state, kept, abstain, partial, stop),
        "trace": _trace(
            state,
            "verify",
            kept=len(kept),
            cut=len(cut),
            abstain_reason=abstain,
            stop_reason=stop,
            partial=partial,
            filtered_count=state.get("filtered_count", 0),
        ),
    }
