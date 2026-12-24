"""``draft_requirements``: PRD to technical requirements, with the open questions named."""

from __future__ import annotations

import re
from typing import Any

from prototyper import router
from prototyper.calls import structured_call, wrap_prd, wrap_requirements
from prototyper.checks import check_requirements, required_headings
from prototyper.nodes import (
    NodeContext,
    NodeFailed,
    build_system,
    draft_at_the_gate,
    read_prd,
    trace_context,
    typed_json,
    write_with_rev,
)
from prototyper.schemas import Question, Requirements
from prototyper.sections import Fence, track_fence
from prototyper.state import GraphState, rule_hits

TRACK_QUESTION = Question(
    id="q-track",
    text="Is this a system that calls a model, or a model to be fitted (agent or ml)?",
    kind="track",
    deferrable=False,
)
DEFERRED_TRIGGER = "the answer is known and the requirements are next revised"
_H2 = re.compile(r"^## +(.+?)\s*$")
_DEFERRED_LINE = re.compile(r"^\s*(?:[-*]\s*)?DEFERRED\b.*$")


def is_deferred(value: str) -> bool:
    return value.strip().lower() == "deferred"


def deferred_lines(questions: list[dict[str, Any]], answers: dict[str, str]) -> list[str]:
    """`DEFERRED — <question>: when <trigger>` lines, written by code, never by the model."""
    text_of = {q["id"]: q["text"] for q in questions}
    lines = []
    for qid, value in answers.items():
        if is_deferred(value):
            text = " ".join(text_of.get(qid, qid).split())
            lines.append(f"- DEFERRED — {text}: when {DEFERRED_TRIGGER}")
    return lines


def previous_deferred(draft: str) -> list[str]:
    out: list[str] = []
    fence: Fence | None = None
    for line in draft.splitlines():
        fence, is_fence = track_fence(line, fence)
        if not is_fence and fence is None and _DEFERRED_LINE.match(line):
            out.append(line.strip())
    return out


def insert_deferred(markdown: str, lines: list[str]) -> str:
    """Append lines not already present to the end of the `## Deferred` section.
    Unchanged when the heading is missing (the requirements check then fails loudly)."""
    lines = [ln for ln in dict.fromkeys(lines) if ln not in markdown]
    if not lines:
        return markdown
    src = markdown.splitlines()
    start = end = None
    fence: Fence | None = None
    for i, line in enumerate(src):
        fence, is_fence = track_fence(line, fence)
        if is_fence or fence is not None:
            continue
        h = _H2.match(line)
        if h and start is None and h.group(1).startswith("Deferred"):
            start = i
        elif h and start is not None:
            end = i
            break
    if start is None:
        return markdown
    end = len(src) if end is None else end
    cut = end
    while cut > start + 1 and not src[cut - 1].strip():
        cut -= 1
    return "\n".join(src[:cut] + lines + src[cut:]).rstrip("\n") + "\n"


def normalise_questions(questions: list[Question], track: str) -> list[Question]:
    """For an unknown track the first question is the track question (enforced in code)."""
    if track != "unknown":
        return questions
    tracks = [q for q in questions if q.kind == "track"]
    rest = [q for q in questions if q.kind != "track"]
    return [tracks[0] if tracks else TRACK_QUESTION, *tracks[1:], *rest]


def draft_requirements(state: GraphState, ctx: NodeContext) -> dict[str, Any]:
    ctx.bind(state)
    run, tracer = ctx.require()
    tracer.start("draft_requirements")
    prd = read_prd(state)

    gate = state.get("gate1") or {}
    revising = gate.get("decision") == "revise" and bool(state.get("requirements_path"))
    out: dict[str, Any] = {}
    track = state.get("track") or "unknown"
    override = gate.get("track_override") if revising else None
    if override in ("agent", "ml"):
        track = override
        out["track"] = override
        out["track_source"] = "human"
    ml_component = bool(state.get("ml_component", False))  # D6: sections only; flag set below
    # An unreadable count cannot rule ML out, so it keeps the ML headings required: the same
    # direction as a tie (contract 6). Gate 1 shows that count as null, not 0. This sets the
    # flag only; which spec sections load still follows D6 (`ml_component` from state).
    ml_hits = rule_hits(state, "ml_hits")
    rule_ml = ml_hits is None or ml_hits >= 1
    # A1: the code-side part of the flag is known before the first call, so the model is told
    # the headings it will be checked against. The reply can only add to it.
    flag_before = ml_component or rule_ml

    loaded = router.assemble("draft_requirements", track, ml_component)
    trace_context(tracer, "draft_requirements", loaded)

    def system_for(flag: bool) -> str:
        return build_system("draft_requirements", track, loaded, ml_component=flag)

    payload: dict[str, Any] = {
        "track": track,
        "ml_component_so_far": ml_component,
        "required_headings": required_headings(track, flag_before),
    }
    answers = dict(gate.get("answers") or {}) if revising else {}
    gate_revisions = int(state.get("gate1_revisions", 0))
    previous_draft = ""
    # The copy of a replaced draft is numbered by drafts written, not by revises counted: an
    # invalid decision redrafts without counting (A14) and still owes its own copy. A
    # checkpoint from before this key existed falls back to the old numbering.
    draft_no = int(state.get("requirements_revision", max(gate_revisions - 1, 0)))
    rev_rel = f"requirements.rev{draft_no}.md"
    if revising:
        previous_draft = draft_at_the_gate(run, state["requirements_path"], rev_rel)
        payload["revision"] = {
            "feedback": gate.get("feedback", ""),
            "gate_error": state.get("gate1_error"),
            "answers": {k: v for k, v in answers.items() if not is_deferred(v)},
            "deferred_question_ids": [k for k, v in answers.items() if is_deferred(v)],
            "previous_open_questions": [
                {"id": q["id"], "text": q["text"]} for q in state.get("open_questions", [])
            ],
        }
    deferred = deferred_lines(state.get("open_questions", []), answers) if revising else []
    deferred += previous_deferred(previous_draft)
    user = wrap_prd(prd) + "\n\n"
    if revising:  # the previous draft is model output: fenced as data, not left in the payload
        user += wrap_requirements(previous_draft) + "\n\n"
    user += typed_json(payload)

    def call(user_text: str, system_text: str) -> Requirements:
        reply = structured_call(
            ctx.port,
            node="draft_requirements",
            system=system_text,
            user=user_text,
            schema=Requirements,
            tracer=tracer,
        )
        assert isinstance(reply, Requirements)
        return reply

    def finish(reply: Requirements) -> tuple[str, Any]:
        # A1: the model cannot turn the flag off when the detector saw an ML signal.
        flag = bool(reply.ml_component) or flag_before
        markdown = insert_deferred(reply.markdown, deferred)
        return markdown, check_requirements(markdown, track=track, ml_component=flag)

    reply = call(user, system_for(flag_before))
    markdown, report = finish(reply)
    if not report.passed:
        tracer.event("requirements.check_failed", failures=report.failures, attempt=1)
        # The reply may have set the flag where the prompt did not: the repair names the
        # headings it will be checked against, in the payload and in the system text.
        flag = bool(reply.ml_component) or flag_before
        retry = (
            user
            + "\n\n"
            + typed_json(
                {
                    "check_failures": report.failures,
                    "required_headings": required_headings(track, flag),
                }
            )
        )
        reply = call(retry, system_for(flag))
        markdown, report = finish(reply)
        if not report.passed:
            tracer.event("requirements.check_failed", failures=report.failures, attempt=2)
            raise NodeFailed(f"draft_requirements: check failed twice: {report.failures}")

    ml_flag = bool(reply.ml_component) or rule_ml
    questions = normalise_questions(reply.open_questions, track)
    write_with_rev(run, "requirements.md", rev_rel, markdown, revising=revising)

    out.update(
        {
            "requirements_path": "requirements.md",
            "open_questions": [q.model_dump(mode="json") for q in questions],
            "ml_component": ml_flag,
            "requirements_track": track,
            "requirements_revision": draft_no + 1 if revising else 0,
            "spent_usd": ctx.meter.spent,
        }
    )
    tracer.done(
        "draft_requirements",
        track=track,
        ml_component=ml_flag,
        open_questions=[q.id for q in questions],
        revising=revising,
    )
    return out
