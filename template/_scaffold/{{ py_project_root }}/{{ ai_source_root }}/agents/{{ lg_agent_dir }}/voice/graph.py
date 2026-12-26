"""The voice graph: a text-turn loop driven by an injected model.

One invocation is one caller turn. The loop asks the model for a turn, parses it strictly,
and routes it: `say` is collected, `tool_call` goes through the guard, `confirm` goes through
the gate, `end` stops. Stop rules live in code and none of them asks the model:

  0. tenant unreadable, or carried state invalid       -> refused
  1. two bad turns in a row                            -> abstained (bad_turns)
  2. max_steps turns without a stop                    -> abstained (max_steps)
  3. a fatal guard refusal (forbidden-argument limit)  -> refused
  4. a read-back was produced: the caller must answer  -> awaiting_caller
  5. confirm: written, stale, incomplete or not_confirmed
  6. the model ends the session                        -> ended, or abstained

Abstaining is a legitimate terminal state, not an exception. The read-back is rendered by
code from the draft, never written by the model, and a read-back always ends the invocation:
the caller's yes can only confirm something they heard in an earlier invocation.

The caller carries `guard`, `shown` and `draft` between invocations (the graph has no
checkpointer); each is validated on entry, and a bad one refuses or, for `shown`, reads as
"nothing read back" (stale). Tenant scope comes from `config["configurable"]`, never from
a model argument. `spent_usd` is injected; the default reports 0.0 because this slice never
calls a paid model. Replace it with a real meter before wiring a live one: None refuses.

`model` is injected and scripted in tests. There is no production default on purpose.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Awaitable, Callable, Mapping
from typing import Any, Literal

from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph

from .confirm import ConfirmGate, Draft, Shown, render_readback
from .envelope import BadTurn, Confirm, End, Say, ToolCall, escalate, parse_turn
from .guard import Allowed, ToolGuard, Validator, VoiceLimits
from .state import VoiceState

log = logging.getLogger(__name__)

Model = Callable[[dict[str, Any]], Awaitable[Any]]
Tool = Callable[[dict[str, Any], str], Awaitable[Any]]

DEFAULT_MAX_STEPS = 8
_YES = frozenset({"yes", "yeah", "yep", "correct", "confirm", "that's right", "thats right"})
_TOKEN_END = re.compile(r"[\s.!]+$")


def _items_valid(args: dict[str, Any]) -> bool:
    items = args.get("items")
    return (
        set(args) == {"items"}
        and isinstance(items, list)
        and all(isinstance(i, str) for i in items)
    )


def _any_mapping(args: dict[str, Any]) -> bool:
    return isinstance(args, dict)


def is_yes(utterance: str) -> bool:
    """English only, exact. A caller who says anything else has not confirmed."""
    return _TOKEN_END.sub("", utterance.strip().lower()) in _YES


def derive_asked(utterance: str, shown: Shown | None) -> tuple[int, str] | None:
    """What the caller is confirming, from their own words and what they last heard.
    None when the utterance is not a yes. With nothing read back the pair is a sentinel that
    can never match, so the gate calls it stale."""
    if not is_yes(utterance):
        return None
    if shown is None:
        return (-1, "")
    return (shown.version, shown.hash)


def _spent_zero() -> float | None:
    return 0.0


def build_graph(
    model: Model,
    *,
    tools: Mapping[str, Tool] | None = None,
    validators: Mapping[str, Validator] | None = None,
    gate: ConfirmGate | None = None,
    limits: VoiceLimits | None = None,
    max_steps: int = DEFAULT_MAX_STEPS,
    spent_usd: Callable[[], float | None] = _spent_zero,
):
    tools = dict(tools or {})
    checks: dict[str, Validator] = {"update_draft": _items_valid}
    for name in tools:
        checks[name] = dict(validators or {}).get(name, _any_mapping)
    gate = gate or ConfirmGate()

    def _view(state: VoiceState, draft: Draft | None) -> dict[str, Any]:
        # Built in code from turn state only: no config, tenant or credential enters it.
        return {
            "utterance": state["utterance"],
            "draft": draft.to_dict() if draft else None,
            "tool_results": list(state.get("tool_results", [])),
            "error": state.get("last_error", ""),
        }

    def _stop(status: str, reason: str, **extra: Any) -> dict[str, Any]:
        log.info("voice.stop status=%s reason=%s", status, reason[:80])
        return {"status": status, "reason": reason, **extra}

    async def enter(state: VoiceState, config: RunnableConfig) -> dict[str, Any]:
        tenant = ((config or {}).get("configurable") or {}).get("tenant_id")
        if not isinstance(tenant, str) or not tenant.strip():
            return _stop("refused", "tenant_unreadable")
        raw = state.get("guard")
        try:
            guard = ToolGuard.from_json(raw, checks, limits) if raw else ToolGuard(checks, limits)
        except ValueError:
            return _stop("refused", "bad_guard_state")
        guard.begin_turn()
        draft_in = state.get("draft")
        if draft_in is not None and Draft.from_dict(draft_in) is None:
            return _stop("refused", "bad_draft_state")
        shown = Shown.from_dict(state.get("shown"))
        return {
            "guard": guard.to_json(),
            "shown": shown.to_dict() if shown else None,
            "steps": 0,
            "bad_turns": 0,
            "replies": [],
            "tool_results": [],
            "last_error": "",
            "status": "running",
            "reason": "",
        }

    async def turn(state: VoiceState, config: RunnableConfig) -> dict[str, Any]:
        tenant = config["configurable"]["tenant_id"]
        steps = state.get("steps", 0)
        if steps >= max_steps:
            return _stop("abstained", "max_steps")
        update: dict[str, Any] = {"steps": steps + 1}
        draft = Draft.from_dict(state.get("draft")) if state.get("draft") else None
        try:
            raw = await model(_view(state, draft))
        except Exception as exc:
            # Class name only: a provider error can carry a key or a request body.
            log.warning("voice.model_error error_class=%s", type(exc).__name__)
            return {**update, **_stop("abstained", "model_error")}
        parsed = parse_turn(raw)

        if isinstance(parsed, BadTurn):
            bad = state.get("bad_turns", 0) + 1
            if escalate(bad) is not None:
                return {**update, **_stop("abstained", "bad_turns")}
            return {**update, "bad_turns": bad, "last_error": parsed.reason}
        update.update({"bad_turns": 0, "last_error": ""})

        if isinstance(parsed, Say):
            return {**update, "replies": [*state.get("replies", []), parsed.text]}
        if isinstance(parsed, End):
            if parsed.abstain:
                return {**update, **_stop("abstained", parsed.reason or "model_ended")}
            return {**update, **_stop("ended", parsed.reason or "model_ended")}
        if isinstance(parsed, ToolCall):
            return {**update, **await _tool(state, parsed, draft, tenant)}
        return {**update, **_confirm(state, parsed, draft)}

    async def _tool(
        state: VoiceState, call: ToolCall, draft: Draft | None, tenant: str
    ) -> dict[str, Any]:
        guard = ToolGuard.from_json(state["guard"], checks, limits)  # type: ignore[arg-type]
        verdict = guard.check(call.name, call.args, spent_usd())
        out: dict[str, Any] = {"guard": guard.to_json()}
        results = list(state.get("tool_results", []))
        if not isinstance(verdict, Allowed):
            log.warning("voice.tool_refused reason=%r", verdict.reason[:120])
            results.append({"tool": call.name[:60], "refused": verdict.reason})
            if verdict.fatal:
                return {**out, **_stop("refused", verdict.reason)}
            return {**out, "tool_results": results}
        if call.name == "update_draft":
            new = Draft((draft.version if draft else 0) + 1, {"items": list(call.args["items"])})
            shown = render_readback(new)
            return {
                **out,
                "draft": new.to_dict(),
                "shown": shown.to_dict(),
                "replies": [*state.get("replies", []), shown.text],
                **_stop("awaiting_caller", "read_back"),
            }
        try:
            result = await tools[call.name](call.args, tenant)
            results.append({"tool": call.name, "result": result})
        except Exception as exc:
            log.warning("voice.tool_error tool=%s error_class=%s", call.name, type(exc).__name__)
            results.append({"tool": call.name, "error": "tool_failed"})
        return {**out, "tool_results": results}

    def _confirm(state: VoiceState, turn_: Confirm, draft: Draft | None) -> dict[str, Any]:
        shown = Shown.from_dict(state.get("shown"))
        asked = derive_asked(state["utterance"], shown)
        if asked is None:
            return _stop("not_confirmed", "caller_did_not_say_yes")
        # The pair the gate acts on comes from the caller's words and the last read-back.
        # Fields the model supplied are never used, and a pair that disagrees is refused.
        supplied = (turn_.version, turn_.hash)
        if supplied != (None, None) and supplied != asked:
            return _stop("refused", "confirm_fields_disagree")
        result = gate.confirm(asked[0], asked[1], shown, draft)
        if result.outcome == "stale" and result.readback is not None:
            return _stop(
                "stale",
                result.reason,
                shown=result.readback.to_dict(),
                replies=[*state.get("replies", []), result.readback.text],
            )
        return _stop(result.outcome, result.reason or result.outcome)

    def after_enter(state: VoiceState) -> Literal["turn", "__end__"]:
        return "turn" if state.get("status") == "running" else END

    def after_turn(state: VoiceState) -> Literal["turn", "__end__"]:
        return "turn" if state.get("status") == "running" else END

    builder = (
        StateGraph(VoiceState)
        .add_node("enter", enter)
        .add_node("turn", turn)
        .add_edge(START, "enter")
        .add_conditional_edges("enter", after_enter)
        .add_conditional_edges("turn", after_turn)
    )
    # Backstop only: max_steps above is the real stop.
    return builder.compile().with_config(recursion_limit=max_steps + 8)
