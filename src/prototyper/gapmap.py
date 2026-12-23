"""Map design components onto copier answers, and report what no answer can render.

A static table over ``ComponentKind``. Where a component carries a value the kind alone does
not (a vector backend, a deployment target) the value is read from the component's own name
and description against the live choices. Design rule: every component maps to an answer the
design asked for or to a named gap, never to a value the design did not name. When no choice
matches, the answer key is left unset (copier applies its own default) and the gap says so.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from prototyper.answers import ANSWER_KINDS, Rejection, validate_answers
from prototyper.schemas import Component, ComponentKind


@dataclass(frozen=True)
class Mapping:
    kind: ComponentKind
    answers: dict[str, Any] | None
    gap: str | None
    by_hand: bool = False
    note: str | None = None  # the value rests on a default the design did not state


@dataclass(frozen=True)
class GapItem:
    kind: str
    name: str
    reason: str


@dataclass
class RenderPlan:
    answers: dict[str, Any]
    gaps: list[GapItem] = field(default_factory=list)
    by_hand: list[GapItem] = field(default_factory=list)
    notes: list[GapItem] = field(default_factory=list)
    rejected: list[Rejection] = field(default_factory=list)


K = ComponentKind

_TOOL = {
    K.tool_search: "search",
    K.tool_filesystem: "filesystem",
    K.tool_github: "github",
    K.tool_database: "database",
    K.tool_mcp: "mcp",
    K.tool_custom: "custom",
}
_BY_HAND = (K.prompt_design, K.context_assembly, K.loop_design)

# (answer name, the template's usual default, quoted in the gap text only; never emitted)
_VALUED = {
    K.vector_store: ("vector_backend", "duckdb"),
    K.corpus_pipeline: ("corpus_pipeline_kind", "markdown_jsonl"),
    K.observability: ("observability_provider", "langfuse"),
    K.deployment: ("deployment_target", "docker"),
}

# Every answer name this table can emit; a test checks each against copier.yaml.
USED_ANSWERS = frozenset(
    {
        "project_type",
        "primary_chat_agent",
        "agent_tools",
        "agent_memory",
        "human_approval",
        "include_rag_agent",
        "vector_backend",
        "corpus_pipeline_kind",
        "enable_postgres_checkpointer",
        "observability_provider",
        "include_security_guards",
        "include_interaction_evals",
        "deployment_target",
        "external_systems",
    }
)
assert set(ANSWER_KINDS) >= USED_ANSWERS


def _pattern(value: str) -> re.Pattern[str]:
    """A choice value as a whole-token pattern; ``_``, ``-`` and spaces are interchangeable.

    A single-word value hyphen-joined to another word (``memory-efficient``) is a compound
    modifier, not a mention of the choice, so it does not match.
    """
    tokens = [re.escape(t) for t in re.split(r"[\s_-]+", value.lower()) if t]
    return re.compile(
        r"(?<![a-z0-9])(?<![a-z0-9]-)" + r"[\s_-]+".join(tokens) + r"(?![a-z0-9])(?!-[a-z0-9])"
    )


def _hits(text: str, values: list[str]) -> list[str]:
    lowered = text.lower()
    return [v for v in values if _pattern(v).search(lowered)]


def _resolve(component: Component, values: list[str]) -> tuple[str | None, list[str]]:
    """(the single choice the component names, candidates when it names several).

    A lone match in the name beats the description; several distinct matches with no such
    tiebreak are returned as candidates and never guessed between.
    """
    in_name = _hits(component.name, values)
    in_desc = _hits(component.description, values)
    union = [v for v in values if v in in_name or v in in_desc]
    if len(union) == 1:
        return union[0], []
    if len(in_name) == 1:
        return in_name[0], []
    return None, union


def _valued(component: Component, key: str, usual: str, choices: dict[str, list[str]]) -> Mapping:
    picked, candidates = _resolve(component, choices.get(key, []))
    if picked is not None:
        return Mapping(component.kind, {key: picked}, None)
    asked = f"{component.name!r}" + (f" ({component.description})" if component.description else "")
    if candidates:
        why = f"{key} is ambiguous for {asked}: it names {', '.join(candidates)}"
    else:
        why = f"no copier choice for {key} matches {asked}"
    return Mapping(
        component.kind,
        None,
        f"{why}; no answer is set, so the scaffold renders copier's own default "
        f"for {key} (usually {usual})",
    )


# Phrasings that state an approval level without using the choice word itself.
_APPROVAL_PHRASES = {
    "always": ("every", "all writes"),
    "none": ("never", "no approval"),
}


def _approval(component: Component, choices: dict[str, list[str]]) -> Mapping:
    levels = choices.get("human_approval") or ["none", "sometimes", "always"]
    found: set[str] = set()
    for text in (component.name, component.description):
        found.update(_hits(text, levels))
        for level, phrases in _APPROVAL_PHRASES.items():
            if level in levels and _hits(text, list(phrases)):
                found.add(level)
    if len(found) == 1:
        # copier's human_approval is an enum (none|sometimes|always), not a bool.
        return Mapping(component.kind, {"human_approval": found.pop()}, None)
    # No level can be read from the design, so none is sent: copier applies the default
    # its own `human_approval` question declares, and this file holds no second copy of
    # that default to drift from it. The note is what puts the choice in the gap report.
    if found:
        why = f"names more than one level ({', '.join(sorted(found))}); the design must pick one"
    else:
        why = "does not state a level"
    return Mapping(
        component.kind,
        {},
        None,
        note=(
            f"human_approval: {component.name!r} {why}; no answer was sent, so the default "
            "of the human_approval question in copier.yaml applies"
        ),
    )


def map_component(component: Component, choices: dict[str, list[str]] | None = None) -> Mapping:
    choices = choices or {}
    kind = component.kind
    if kind in _TOOL:
        return Mapping(kind, {"agent_tools": [_TOOL[kind]]}, None)
    if kind is K.memory_conversation:
        return Mapping(kind, {"agent_memory": "conversation"}, None)
    if kind is K.memory_long_term:
        return Mapping(kind, {"agent_memory": "long_term"}, None)
    if kind is K.human_approval:
        return _approval(component, choices)
    if kind is K.rag:
        return Mapping(kind, {"include_rag_agent": True}, None)
    if kind in _VALUED:
        key, default = _VALUED[kind]
        return _valued(component, key, default, choices)
    if kind is K.postgres_checkpointer:
        return Mapping(kind, {"enable_postgres_checkpointer": True}, None)
    if kind is K.security_guards:
        return Mapping(kind, {"include_security_guards": True}, None)
    if kind is K.interaction_evals:
        return Mapping(kind, {"include_interaction_evals": True}, None)
    if kind is K.ml_model:
        return Mapping(kind, {"project_type": "ml_model"}, None)
    if kind is K.chat_ui:
        return Mapping(kind, {"project_type": "chat_app"}, None)
    if kind is K.agent_loop:
        return Mapping(kind, {"primary_chat_agent": "lg_agent", "project_type": "agent"}, None)
    if kind is K.external_system:
        values = choices.get("external_systems", [])
        hits = [
            v
            for v in values
            if v in _hits(component.name, values) or v in _hits(component.description, values)
        ]
        if hits:
            return Mapping(kind, {"external_systems": hits}, None)
        return Mapping(
            kind, None, "external system names no value copier's external_systems offers"
        )
    if kind in _BY_HAND:
        return Mapping(kind, None, None, by_hand=True)
    return Mapping(kind, None, "no copier question renders this")


_SPECIFICITY = {"rag": 3, "agent": 2, "chat_app": 1}


def _merge(parts: list[dict[str, Any]]) -> dict[str, Any]:
    merged: dict[str, Any] = {}
    for part in parts:
        for key, value in part.items():
            if key == "project_type":
                continue  # decided in build_plan
            if isinstance(value, list):
                merged[key] = sorted(set(merged.get(key, [])) | set(value))
            elif key == "agent_memory" and merged.get(key) == "long_term":
                continue  # the more durable memory wins
            else:
                merged[key] = value
    return merged


def build_plan(
    components: list[Component],
    track: str,
    choices: dict[str, list[str]],
    *,
    project_name: str | None = None,
    default_name: str = "Prototype",
) -> RenderPlan:
    gaps: list[GapItem] = []
    by_hand: list[GapItem] = []
    notes: list[GapItem] = []
    parts: list[dict[str, Any]] = []
    agent_types: set[str] = set()
    for component in components:
        m = map_component(component, choices)
        item = GapItem(str(m.kind), component.name, m.gap or "")
        if m.note:
            notes.append(GapItem(str(m.kind), component.name, m.note))
        if m.by_hand:
            by_hand.append(
                GapItem(str(m.kind), component.name, "design content the template never renders")
            )
        elif m.answers is None:
            gaps.append(item)
        else:
            if m.kind is K.ml_model and track != "ml":
                gaps.append(
                    GapItem(
                        str(m.kind),
                        component.name,
                        "a fitted model inside an agent has no agent-track render; "
                        "project_type stays an agent type",
                    )
                )
                continue
            parts.append(m.answers)
            if "project_type" in m.answers:
                agent_types.add(m.answers["project_type"])
        if m.kind is K.rag:
            agent_types.add("rag")
    if track == "ml":
        project_type = "ml_model"
    else:
        project_type = max(agent_types & set(_SPECIFICITY), key=_SPECIFICITY.get, default="agent")
    proposed = _merge(parts)
    proposed["project_type"] = project_type
    proposed["project_name"] = project_name if project_name is not None else default_name
    accepted, rejected = validate_answers(proposed, choices)
    if "project_name" not in accepted:  # a hostile or malformed name: fall back, never repair
        fallback, _ = validate_answers({"project_name": default_name}, choices)
        accepted["project_name"] = fallback.get("project_name", "Prototype")
    for r in rejected:
        if r.key != "project_name":
            gaps.append(GapItem("answer_rejected", r.key, f"{r.value!r}: {r.reason}"))
    return RenderPlan(answers=accepted, gaps=gaps, by_hand=by_hand, notes=notes, rejected=rejected)


def render_gap_report(plan: RenderPlan, *, run_id: str) -> str:
    lines = [f"# Gap report ({run_id})", ""]
    lines += ["## Gaps (capabilities no answer renders)", ""]
    lines += [f"- {g.kind}: {g.name} - {g.reason}" for g in plan.gaps] or ["None."]
    lines += ["", "## To be built by hand (design content the template never renders)", ""]
    lines += [f"- {g.kind}: {g.name}" for g in plan.by_hand] or ["None."]
    lines += ["", "## Notes (an answer rests on a default the design did not state)", ""]
    lines += [f"- {g.kind}: {g.name} - {g.reason}" for g in plan.notes] or ["None."]
    lines.append("")
    return "\n".join(lines)
