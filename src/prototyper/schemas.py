"""Pydantic v2 schemas for the prototyping agent (spec § Prompt and § HITL).

Every model is ``extra="forbid"``: a field the schema does not name is a schema failure,
not something to ignore.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from review.models import FindingShape


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TrackDecision(_Strict):
    track: Literal["agent", "ml", "unknown"]
    evidence: list[str]
    reason: str


class Question(_Strict):
    id: str
    text: str
    kind: Literal["track", "fact"]
    deferrable: bool


class Requirements(_Strict):
    markdown: str
    open_questions: list[Question]  # required: a missing field is a schema failure
    ml_component: bool


class ComponentKind(StrEnum):
    """The vocabulary the scaffold step reads (research F4)."""

    chat_ui = "chat_ui"
    agent_loop = "agent_loop"
    tool_search = "tool_search"
    tool_filesystem = "tool_filesystem"
    tool_github = "tool_github"
    tool_database = "tool_database"
    tool_mcp = "tool_mcp"
    tool_custom = "tool_custom"
    memory_conversation = "memory_conversation"
    memory_long_term = "memory_long_term"
    human_approval = "human_approval"
    rag = "rag"
    vector_store = "vector_store"
    corpus_pipeline = "corpus_pipeline"
    postgres_checkpointer = "postgres_checkpointer"
    observability = "observability"
    security_guards = "security_guards"
    interaction_evals = "interaction_evals"
    ml_model = "ml_model"
    deployment = "deployment"
    external_system = "external_system"
    prompt_design = "prompt_design"
    context_assembly = "context_assembly"
    loop_design = "loop_design"
    other = "other"


class Component(_Strict):
    kind: ComponentKind
    name: str
    description: str

    @model_validator(mode="after")
    def _other_needs_description(self) -> Component:
        if self.kind is ComponentKind.other and not self.description.strip():
            raise ValueError("a component of kind 'other' needs a non-empty description")
        return self


class Design(_Strict):
    markdown: str
    components: list[Component]


class ReviewerFindings(_Strict):
    """Envelope for one reviewer's reply: the port returns objects, never a bare list.

    Each item is held to the finding's shape here, so the live port can send the schema as
    structured output. Shape is not validity: the review node still checks every finding
    with review.validate (A3), because a well-typed finding can carry the wrong id prefix
    or quote a span the design does not contain."""

    findings: list[FindingShape]


class GateDecision(_Strict):
    decision: Literal["approve", "revise", "abort"]
    feedback: str = ""
    answers: dict[str, str] = Field(default_factory=dict)
    track_override: Literal["agent", "ml"] | None = None
    # Required. The `decision_token` of the gate payload this decision answers. A decision
    # is refused unless it matches the gate that is pending, so a retry of an
    # already-consumed decision cannot be taken by the next gate.
    token: str
