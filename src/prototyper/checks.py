"""Deterministic acceptance checks run before any reviewer (spec § Harness).

A document that is empty or under ``MIN_CHARS`` is an error, never a pass. The unsourced and
citation rates are reported in ``metrics`` and never fail a check (spec: reported, not gating).
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from prototyper import baseline
from prototyper.sections import Fence, load_section, track_fence

MIN_CHARS = 400
MIN_AGENT_HEADINGS = 13  # a changed Output format must fail loudly, never lower this

REQUIREMENT_HEADINGS = (
    "## Goal",
    "## Functional requirements",
    "## Non-functional requirements",
    "## Constraints",
    "## Open questions",
    "## Deferred",
)
REQUIREMENT_HEADINGS_ML = ("## Baseline metric", "## Leakage risks")


def required_headings(track: str, ml_component: bool) -> list[str]:
    """The one rule for which level-2 headings the requirements must carry. The prompt
    wrapper, the payload and ``check_requirements`` all call this."""
    heads = list(REQUIREMENT_HEADINGS)
    if track == "ml" or ml_component:
        heads += REQUIREMENT_HEADINGS_ML
    return heads


ML_DESIGN_HEADINGS = (
    "Grounding",
    "Scale",
    "ML design",
    "Harness",
    "HITL",
    "Simulation",
    "Findings",
    "Measurement",
    "Open questions",
)
ML_STAMP = "PRE-DATA / UNCONFIRMED"
# The one definition. The design's `## Grounding` section must carry this line (check_design);
# the prompt wrapper tells the model to write it.
GROUNDING_LINE = "Librarian: unavailable — not wired in v1"

_H2 = re.compile(r"^## +(.+?)\s*$")
_TRIGGER = re.compile(r"\b(when|once|if|until|forced by|trigger|after)\b", re.IGNORECASE)


@dataclass
class CheckReport:
    passed: bool
    failures: list[str] = field(default_factory=list)
    metrics: dict[str, Any] = field(default_factory=dict)


class OutputFormatChanged(RuntimeError):
    """The proto-design Output format no longer yields enough template headings."""


def h2_headings(markdown: str) -> list[str]:
    """Level-2 headings outside fenced code blocks, text only."""
    out: list[str] = []
    fence: Fence | None = None
    for line in markdown.splitlines():
        fence, is_fence = track_fence(line, fence)
        if is_fence:
            continue
        if fence is None:
            h = _H2.match(line)
            if h:
                out.append(h.group(1))
    return out


def agent_design_headings(root: Path | None = None) -> list[str]:
    """The ``## `` lines of the fenced template in proto-design "Output format"."""
    text = load_section(".claude/skills/proto-design/SKILL.md", "Output format", root=root).text
    found: list[str] = []
    fence: Fence | None = None
    for line in text.splitlines():
        fence, is_fence = track_fence(line, fence)
        if is_fence:
            continue
        if fence is not None:
            h = _H2.match(line)
            if h:
                found.append(h.group(1))
    if len(found) < MIN_AGENT_HEADINGS:
        raise OutputFormatChanged(
            f"proto-design Output format yields {len(found)} headings, need at least "
            f"{MIN_AGENT_HEADINGS}"
        )
    return found


def design_required_headings(track: str, ml_component: bool, root: Path | None = None) -> list[str]:
    if track == "ml":
        return list(ML_DESIGN_HEADINGS)
    required = agent_design_headings(root)
    if ml_component and "ML design" not in required:
        required.append("ML design")
    return required


def _has_heading(present: list[str], wanted: str) -> bool:
    return any(h == wanted or h.startswith(wanted) for h in present)


def section_lines(markdown: str, heading: str) -> list[str] | None:
    """Lines under the level-2 heading ``## <heading>`` (prefix match, outside code fences),
    up to the next level-2 heading. None when the heading is absent."""
    lines: list[str] | None = None
    fence: Fence | None = None
    for line in markdown.splitlines():
        fence, is_fence = track_fence(line, fence)
        if is_fence or fence is not None:
            if lines is not None:
                lines.append(line)
            continue
        h = _H2.match(line)
        if h:
            if lines is not None:
                break
            if h.group(1) == heading or h.group(1).startswith(heading):
                lines = []
            continue
        if lines is not None:
            lines.append(line)
    return lines


def _grounding_failures(markdown: str) -> list[str]:
    """The `## Grounding` section must contain GROUNDING_LINE as a line of its own. Other
    text in the section is allowed (gate 2 shows the design to a human); only the disclosure
    that the Librarian was not consulted is enforced. A missing heading is reported
    separately as missing_heading."""
    body = section_lines(markdown, "Grounding")
    if body is None:
        return []
    if any(ln.strip() == GROUNDING_LINE for ln in body):
        return []
    return ["grounding_line_missing"]


def _deferred_failures(markdown: str) -> list[str]:
    """Each DEFERRED must be followed by an em dash or colon, three more words and a trigger.

    Closing emphasis or code markers (``*``, ``_``, backtick) may sit between the two.
    """
    failures: list[str] = []
    for paragraph in re.split(r"\n\s*\n", markdown):
        marks = [m.end() for m in re.finditer(r"DEFERRED", paragraph)]
        for i, start in enumerate(marks):
            stop = paragraph.find("DEFERRED", start) if i + 1 < len(marks) else len(paragraph)
            tail = paragraph[start : stop if stop != -1 else len(paragraph)]
            m = re.match(r"[\s*_`]*[—:]\s*(.*)", tail, re.DOTALL)
            rest = m.group(1) if m else ""
            if not (m and len(rest.split()) >= 3 and _TRIGGER.search(rest)):
                snippet = " ".join(paragraph[max(0, start - 8) : start + 60].split())
                failures.append(f"deferred_without_trigger: {snippet}")
    return failures


def check_requirements(markdown: str, *, track: str, ml_component: bool) -> CheckReport:
    failures: list[str] = []
    if len(markdown.strip()) < MIN_CHARS:
        failures.append("too_short")
    present = [f"## {h}" for h in h2_headings(markdown)]
    required = required_headings(track, ml_component)
    failures += [f"missing_heading: {h}" for h in required if h not in present]
    return CheckReport(not failures, failures, {"chars": len(markdown)})


def check_design(
    markdown: str,
    components: list[Any],
    *,
    track: str,
    ml_component: bool,
    repo_root: Path | str,
    map_component: Callable[[Any], Any],
) -> CheckReport:
    failures: list[str] = []
    if len(markdown.strip()) < MIN_CHARS:
        failures.append("too_short")
    present = h2_headings(markdown)
    for wanted in design_required_headings(track, ml_component):
        if not _has_heading(present, wanted):
            failures.append(f"missing_heading: ## {wanted}")
    failures += _grounding_failures(markdown)
    failures += _deferred_failures(markdown)

    citations = baseline.resolve_citations(markdown, repo_root)
    failures += [f"citation_unresolved: {ref}" for ref in citations.unresolved]

    if not components:
        failures.append("no_components")
    for component in components:
        mapped = map_component(component)
        if not (
            getattr(mapped, "answers", None)
            or getattr(mapped, "gap", None)
            or getattr(mapped, "by_hand", False)
        ):
            failures.append(f"component_unmapped: {getattr(component, 'name', component)}")

    if track == "ml" or ml_component:
        if ML_STAMP not in markdown:
            failures.append(f"missing_stamp: {ML_STAMP}")
        if not re.search(r"(?i)baseline metric", markdown):
            failures.append("missing_baseline_metric")
        if not any("leakage" in h.lower() for h in present):
            failures.append("missing_leakage_heading")

    unsourced = baseline.unsourced_rate(markdown)
    metrics = {
        "unsourced_rate": unsourced.rate,
        "unsourced_count": unsourced.count,
        "number_total": unsourced.total,
        "citation_rate": citations.rate,
        "citations_total": citations.total,
        "citations_unresolved": list(citations.unresolved),
        "chars": len(markdown),
        # url / named citations: informational only, never graded and never a failure
        "citations_unchecked": list(citations.unchecked),
    }
    return CheckReport(not failures, failures, metrics)
