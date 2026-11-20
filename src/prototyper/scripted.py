"""Scripted model port: the only port tests and the dry run use."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Mapping

from pydantic import BaseModel

from prototyper.calls import GROUNDING_LINE
from prototyper.checks import ML_STAMP, design_required_headings
from prototyper.ports import ModelResult, Usage

Responder = Callable[[str, str], dict]


class ScriptedModelPort:
    name = "scripted"
    is_paid = False

    def __init__(self, script: Mapping[str, Responder | list[dict]]):
        self._script = {k: (list(v) if isinstance(v, list) else v) for k, v in script.items()}
        self.calls: list[tuple[str, str]] = []

    def complete(
        self, *, node: str, system: str, user: str, schema: type[BaseModel]
    ) -> ModelResult:
        if node not in self._script:
            raise KeyError(f"no script for node {node!r}; an unscripted call is a test bug")
        self.calls.append((node, hashlib.sha256((system + user).encode()).hexdigest()))
        entry = self._script[node]
        if isinstance(entry, list):
            if not entry:
                raise RuntimeError(f"script for node {node!r} is exhausted")
            parsed = entry.pop(0)
        else:
            parsed = entry(system, user)
        return ModelResult(parsed=parsed, usage=Usage(model="scripted"), raw=str(parsed))


# --- Default responders (the dry run's model). They read their inputs out of the prompt, so a
# --- PRD changes the reply, and every reply is built to pass the deterministic checks. Tests
# --- override a node with their own replies; a default never hides an unscripted node.

_PRD_BLOCK = re.compile(r"<prd>\n(.*?)\n</prd>", re.DOTALL)
_ML_WORDS = re.compile(r"\b(predict\w*|forecast\w*|scor(?:e|es|ing)|classif\w*)\b", re.IGNORECASE)
_ML_FLAG = re.compile(
    r"\b(predict\w*|forecast\w*|scor(?:e|es|ing)|classif\w*|fitted model)\b", re.IGNORECASE
)
MIN_WORDS = 8
QUOTE_WORDS = 6


def _prd_of(user: str) -> str:
    m = _PRD_BLOCK.search(user)
    return m.group(1) if m else ""


_FENCE_CLOSERS = ("\n</prd>", "\n</requirements>", "\n</design>")
_REQ_BLOCK = re.compile(r"<requirements>\n(.*?)\n</requirements>", re.DOTALL)


def _payload_of(user: str) -> dict:
    """The JSON payload after the last fenced block; a repair appends a second blob."""
    cut = max(user.rfind(c) for c in _FENCE_CLOSERS)
    tail = user[cut:] if cut != -1 else user
    dec = json.JSONDecoder()
    obj, end = dec.raw_decode(tail[tail.index("{") :])
    rest = tail[tail.index("{") :][end:]
    if "{" in rest:  # the repair's blob overrides the keys it carries (e.g. required_headings)
        obj = obj | dec.raw_decode(rest[rest.index("{") :])[0]
    return obj


def _quote(words: list[str], at: int) -> str:
    start = max(0, min(at, len(words) - 4))
    return " ".join(words[start : start + QUOTE_WORDS])


def track_responder(system: str, user: str) -> dict:
    words = _prd_of(user).split()
    if len(words) < MIN_WORDS:
        return {"track": "unknown", "evidence": [], "reason": "PRD too thin to decide"}
    for i, word in enumerate(words):
        if _ML_WORDS.search(word):
            return {
                "track": "ml",
                "evidence": [_quote(words, i)],
                "reason": "asks for a fitted model",
            }
    return {"track": "agent", "evidence": [_quote(words, 0)], "reason": "describes a system"}


_BASICS = (
    ("q-users", r"\busers?\b", "Who are the users of this system?"),
    ("q-volume", r"\bvolume|per (?:day|week|month)\b", "What request volume is expected?"),
)


def requirements_responder(system: str, user: str) -> dict:
    prd = " ".join(_prd_of(user).split())
    payload = _payload_of(user)
    headings = payload["required_headings"]
    resolved: set[str] = set()
    if "revision" in payload:
        rev = payload["revision"]
        resolved = set(rev.get("answers", {})) | set(rev.get("deferred_question_ids", []))
    questions = []
    if len(prd.split()) < MIN_WORDS:
        for qid, pattern, text in _BASICS:
            if qid not in resolved and not re.search(pattern, prd, re.IGNORECASE):
                questions.append({"id": qid, "text": text, "kind": "fact", "deferrable": True})
    body = {
        "Goal": f"Deliver what the PRD asks for: {prd[:160]}",
        "Functional requirements": "The system accepts a request, produces the result the "
        "PRD describes, and records what it did so a person can review it afterwards.",
        "Non-functional requirements": "Each request completes within a bounded time and "
        "cost, failures are reported to the caller, and nothing is stored beyond the run.",
        "Constraints": "Runs locally for one user, one document per run, and makes no call "
        "that the operator has not approved.",
        "Open questions": "\n".join(f"- {q['id']}: {q['text']}" for q in questions) or "None.",
        "Deferred": "None.",
        "Baseline metric": "The baseline metric is named before any model is fitted.",
        "Leakage risks": "A feature that is only known after the outcome is a leakage risk.",
    }
    parts = ["# Requirements", ""]
    for h in headings:
        name = h.removeprefix("## ")
        parts += [h, "", body.get(name, "Stated by the PRD."), ""]
    return {
        "markdown": "\n".join(parts),
        "open_questions": questions,
        "ml_component": bool(_ML_FLAG.search(prd)),
    }


_FILLER = (
    "The system answers requests for its users and cites its sources. "
    "Each section below states the decision and what it rests on. "
)


def _design_components(requirements: str, track: str, ml_component: bool) -> list[dict]:
    text = requirements.lower()
    comps: list[dict] = []
    if track == "agent":
        comps.append({"kind": "agent_loop", "name": "Agent loop", "description": "the loop"})
    if track == "ml" or ml_component:
        comps.append({"kind": "ml_model", "name": "Model", "description": "the fitted model"})
    if re.search(r"\b(rag|documents?|retriev\w*)\b", text):
        comps.append({"kind": "rag", "name": "Retrieval", "description": "over the documents"})
    if "search" in text:
        comps.append({"kind": "tool_search", "name": "Search", "description": "web search"})
    comps.append({"kind": "prompt_design", "name": "Prompts", "description": "the node prompts"})
    return comps


def design_responder(system: str, user: str) -> dict:
    payload = _payload_of(user)
    req = _REQ_BLOCK.search(user)
    requirements = req.group(1) if req else ""
    track, ml = payload["track"], bool(payload["ml_component"])
    headings = design_required_headings(track, ml)
    if track == "ml" or ml:
        headings = [*headings, "Leakage guards"]
    parts = ["# Design", ""]
    for h in headings:
        body = _FILLER * 2
        if h == "Grounding":
            body += f"\n\n{GROUNDING_LINE}\n\nSee .claude/specs/agent-architecture.md."
        if h == "ML design":
            body += f"\n\n{ML_STAMP}\n\nBaseline metric: majority class on the holdout."
        if h == "Open questions":
            body += "\n\nDEFERRED — memory across sessions: when volume exceeds one run."
        parts += [f"## {h}", "", body, ""]
    if "revision" in payload:
        n = len(payload["revision"].get("findings", []))
        parts.append(f"Revision note: addressed {n} findings.\n")
    return {
        "markdown": "\n".join(parts),
        "components": _design_components(requirements, track, ml),
    }


def reporter_responder(system: str, user: str) -> dict:
    return {"findings": []}


def default_script() -> dict[str, Responder]:
    return {
        "resolve_track": track_responder,
        "draft_requirements": requirements_responder,
        "draft_design": design_responder,
        "review_design": reporter_responder,
    }
