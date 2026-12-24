"""Graph state and the node-to-key write map (spec § Graph).

State values are JSON-native (dict, list, str, int, float, bool, None): the checkpointer
serialises state, so Pydantic models are dumped with ``model_dump(mode="json")`` first.
"""

from __future__ import annotations

from typing import Any, TypedDict


class GraphState(TypedDict, total=False):
    # spec § Graph keys
    prd_path: str
    prd_sha256: str
    prd_snapshot: str  # run-relative path of the PRD copy every later node reads
    run_dir: str
    track: str | None
    track_source: str | None
    track_signals: dict[str, Any]
    track_evidence: list[str]
    track_refusal: str | None  # why code refused the model's track answer; shown at gate 1
    requirements_path: str
    open_questions: list[dict[str, Any]]
    ml_component: bool
    gate1: dict[str, Any]
    design_path: str
    components: list[dict[str, Any]]
    revision: int
    checks: dict[str, Any]
    findings: list[dict[str, Any]]
    verdict: str | None
    gate2: dict[str, Any]
    copier_answers: dict[str, Any]
    gap_report_path: str | None
    scaffold_path: str | None
    # bookkeeping keys
    run_id: str
    slug: str
    requirements_track: str
    requirements_revision: int  # requirements drafts replaced so far; numbers the rev copies
    gate1_revisions: int
    gate2_revisions: int
    loop_end_reason: str | None
    has_blocker: bool
    stall_spans: list[str]
    reporter_failures: list[dict[str, str]]  # reporters not completed, with the reason
    status: str
    course_grounding: str
    gate1_error: str | None
    project_name: str
    spent_usd: float  # A12: per-run spend, written by every model node


# Keys only the CLI seeds before the graph starts; no node writes them. `slug` is not here:
# the CLI may seed it, and intake_prd fills it when absent, so it is in WRITERS["intake_prd"].
SET_BY_CLI: tuple[str, ...] = ("run_id",)

# node -> keys it may write. `track` has two writers on exclusive branches. Bookkeeping keys
# that spec § Graph does not table are assigned to the node that owns the decision they record.
WRITERS: dict[str, tuple[str, ...]] = {
    # `slug` is seeded by the CLI, and intake fills it when absent; `course_grounding` is
    # "not_run" from intake onward (Step 13 text), so intake lists both.
    "intake_prd": (
        "prd_path",
        "prd_sha256",
        "prd_snapshot",
        "run_dir",
        "project_name",
        "status",
        "slug",
        "course_grounding",
    ),
    "route_track": ("track", "track_source", "track_signals"),
    "resolve_track": ("track", "track_source", "track_evidence", "track_refusal", "spent_usd"),
    # `track` and `track_source` only when a gate-1 `track_override` is applied (Step 15).
    "draft_requirements": (
        "track",
        "track_source",
        "requirements_path",
        "open_questions",
        "ml_component",
        "requirements_track",
        "requirements_revision",
        "spent_usd",
    ),
    "requirements_gate": ("gate1", "gate1_revisions", "gate1_error", "status"),
    "draft_design": (
        "design_path",
        "components",
        "revision",
        "course_grounding",
        "spent_usd",
    ),
    "review_design": (
        "checks",
        "findings",
        "verdict",
        "loop_end_reason",
        "has_blocker",
        "stall_spans",
        "reporter_failures",
        "spent_usd",
    ),
    "design_gate": ("gate2", "gate2_revisions", "project_name", "status"),
    "render_scaffold": (
        "copier_answers",
        "gap_report_path",
        "scaffold_path",
        "status",
    ),
}


def rule_hits(state: GraphState, key: str) -> int | None:
    """One of the rule's hit counts (``ml_hits``, ``agent_hits``), or None when unreadable.

    The single reader of ``track_signals`` counts. None means ``route_track`` left no integer
    to read, which is not the same as a count of zero: each caller says what it does then.
    """
    signals = state.get("track_signals")
    hits = signals.get(key) if isinstance(signals, dict) else None
    return hits if isinstance(hits, int) and not isinstance(hits, bool) else None
