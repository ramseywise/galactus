"""The router: spec § Context as a table in code.

``(node, track, ml_component)`` selects sections by ``(file, heading)`` key; the model has no
input into either. Two rules keep it loud: a key that matches nothing raises
(``SectionNotFound``, from ``sections``), and a window over its node's cap raises
``ContextCapExceeded``. Nothing is truncated.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path

from prototyper.sections import Section, durable_question, load_file, load_section

SKILLS = ".claude/skills"
SPECS = ".claude/specs"
PROTO_DESIGN = f"{SKILLS}/proto-design/SKILL.md"
PROTO_RESEARCH = f"{SKILLS}/proto-research/SKILL.md"
ML_SELECT = f"{SKILLS}/ml-select/SKILL.md"
AGENT_UNCERTAINTY = f"{SPECS}/agent-uncertainty.md"
AGENT_ARCHITECTURE = f"{SPECS}/agent-architecture.md"
LANGGRAPH = f"{SPECS}/langgraph.md"
DIMENSIONS = f"{SKILLS}/review-shared/dimensions"
FINDING_SCHEMA = f"{SKILLS}/review-shared/references/finding-schema.md"

# Estimated-token caps (spec § Context). Module-level so a test can lower one.
CAPS: dict[str, int] = {
    "resolve_track": 3_000,
    "draft_requirements": 10_000,
    "draft_design": 25_000,
    "review_design": 12_000,
}

# The durable-question line of every agent-*.md the design node does not load in full.
# agent-voice is never loaded: it applies only to duplex designs. An explicit list, not a
# glob, so a new spec file does not change a prompt silently (a test flags the drift).
DURABLE_QUESTION_SPECS: tuple[str, ...] = (
    "agent-context.md",
    "agent-eval.md",
    "agent-memory.md",
    "agent-observability.md",
    "agent-reliability.md",
    "agent-runtime.md",
    "agent-safety.md",
    "agent-tools.md",
)
NEVER_LOADED = ("agent-voice.md",)

# Review dimensions for design review (spec § Harness): `review-leakage` for ML.
DIMENSIONS_BASE = ("review-intent", "review-architecture", "review-silent-failure")
DIMENSIONS_ML = ("review-leakage",)


class TrackUnknown(ValueError):
    """draft_design refuses to run when the track is unknown."""


class ContextCapExceeded(ValueError):
    def __init__(self, node: str, est: int, cap: int):
        super().__init__(f"{node}: assembled context is ~{est} tokens, cap {cap}")
        self.node = node
        self.est = est
        self.cap = cap


@dataclass(frozen=True)
class LoadedContext:
    sections: list[Section]
    est_tokens: int
    sha256: str


@dataclass(frozen=True)
class RowKey:
    node: str
    track: str
    ml_component: bool
    dimension: str | None = None


def _dimension_stem(dimension: str) -> str:
    stem = dimension.replace("_", "-")
    return stem if stem.startswith("review-") else f"review-{stem}"


def _ml_sections(root: Path | None) -> list[Section]:
    # `## Parked` is a template heading inside the fenced block under "Emit the config", so
    # this one slice carries both the emitted shape and the parked list.
    return [
        load_section(PROTO_RESEARCH, "What each track changes", root=root),
        load_section(ML_SELECT, "Emit the config", root=root),
    ]


def select(
    node: str,
    track: str,
    ml_component: bool = False,
    *,
    dimension: str | None = None,
    root: Path | None = None,
) -> list[Section]:
    ml = track == "ml" or ml_component
    if node == "resolve_track":
        return [load_section(PROTO_RESEARCH, "Track routing", root=root)]

    if node == "draft_requirements":
        # "Stage 0 —" is one `##` section that already contains its `### Stage 0b` and
        # `### Stage 0c` children; the bare key "Stage 0" would match all three headings.
        out = [load_section(PROTO_DESIGN, "Stage 0 —", root=root)]
        if track == "unknown":
            return out
        out = [load_section(PROTO_DESIGN, "Input", root=root), *out]
        out += [
            load_section(AGENT_UNCERTAINTY, "2.", root=root),
            load_section(AGENT_UNCERTAINTY, "3.", root=root),
        ]
        if ml:
            out += _ml_sections(root)
        return out

    if node == "draft_design":
        if track == "unknown":
            raise TrackUnknown("draft_design refuses to run with track=unknown")
        out = [
            load_section(PROTO_DESIGN, "Stage 1", exclude=("4b.",), root=root),
            load_section(PROTO_DESIGN, "Stage 2", root=root),
            load_section(PROTO_DESIGN, "Stage 3", root=root),
            load_section(PROTO_DESIGN, "Output format", root=root),
        ]
        # Every design loads section 0, ML included: ML designs routinely wrap a call to a
        # model. This loads text only; ML designs' headings are not checked for agent parts.
        out.append(load_section(AGENT_ARCHITECTURE, "0.", root=root))
        out += [load_section(AGENT_UNCERTAINTY, h, root=root) for h in ("2.", "3.", "4.")]
        out.append(load_file(LANGGRAPH, root=root))
        out += [durable_question(f"{SPECS}/{n}", root=root) for n in DURABLE_QUESTION_SPECS]
        if ml:
            out += _ml_sections(root)
        return out

    if node == "review_design":
        if not dimension:
            raise ValueError("review_design needs a dimension")
        return [
            load_file(f"{DIMENSIONS}/{_dimension_stem(dimension)}.md", root=root),
            load_file(FINDING_SCHEMA, root=root),
        ]

    raise KeyError(f"no router row for node {node!r}")


def assemble(
    node: str,
    track: str,
    ml_component: bool = False,
    *,
    dimension: str | None = None,
    root: Path | None = None,
) -> LoadedContext:
    sections = select(node, track, ml_component, dimension=dimension, root=root)
    est = sum(s.est_tokens for s in sections)
    cap = CAPS[node]
    if est > cap:
        raise ContextCapExceeded(node, est, cap)
    digest = hashlib.sha256("\n".join(s.sha256 for s in sections).encode()).hexdigest()
    return LoadedContext(sections=sections, est_tokens=est, sha256=digest)


def _rows() -> list[RowKey]:
    rows = [RowKey("resolve_track", "unknown", False)]
    for track in ("agent", "ml", "unknown"):
        rows.append(RowKey("draft_requirements", track, False))
        if track != "unknown":
            rows.append(RowKey("draft_requirements", track, True))
    for track, ml in (("agent", False), ("agent", True), ("ml", True)):
        rows.append(RowKey("draft_design", track, ml))
    for dim in (*DIMENSIONS_BASE, *DIMENSIONS_ML):
        rows.append(RowKey("review_design", "agent", False, dim))
    return rows


ROUTER_ROWS: list[RowKey] = _rows()
