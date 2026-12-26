"""The scorecard writer for the document-assistant evals. Stdlib only, no model, no network.

A card is data; `render` returns text only if `problems` is empty, and `write` calls `render`
before it writes a byte, so a refused card leaves nothing on the stream. The writer refuses:
an unlabelled card (banner, plumbing label, gate-line label), a metric with neither a value nor
a reason (or both), a design bar claimed as reached, and a card missing the figures the slice
is read against.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any, TextIO

BANNER = "DATA: SYNTHETIC"
PLUMBING_LABEL = "PLUMBING CHECK (model: fake): not evidence of answer quality"
GATE_PREFIX = "PLUMBING GATE (model: fake): "
GATE_SUFFIX = "not evidence of answer quality"
DESIGN_BAR_PARTIAL = "partially computed (groundedness not applicable); not claimed met"
REQUIRED_METRICS = (
    "right_contract",
    "recall_at_5",
    "recall_at_5_within_supplier",
    "groundedness",
    "no_clause_refusals",
    "wrong_answers",
)
_MET = re.compile(r"\bmet\b")


class ScorecardRefused(Exception):  # noqa: N818 — reads as the state, like the gateway errors
    """The card broke a writer rule; `problems` lists every rule it broke."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems


@dataclass(frozen=True)
class Metric:
    """One figure: a value or a reason it is not applicable, never both, with provenance."""

    name: str
    value: Any
    reason: str | None
    numerator: int | None
    denominator: int | None
    pool: str
    size: int
    source: str
    bar: str | None = None
    design: str | None = None
    gate: str = ""


@dataclass(frozen=True)
class Section:
    title: str
    metrics: tuple[Metric, ...]
    lines: tuple[str, ...] = ()


@dataclass(frozen=True)
class Scorecard:
    banner: Any
    seed: Any
    gateway: Any
    stage: str
    gate_line: Any
    design_bar: Any
    sections: tuple[Section, ...]
    plumbing_label: Any
    delta: tuple[str, ...]


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _real(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value)


def _metric_problems(metric: Metric) -> list[str]:
    name = metric.name
    out: list[str] = []
    has_reason = metric.reason is not None
    has_value = metric.value is not None
    if has_value and has_reason:
        out.append(f"metric {name}: has both a value and a reason")
    elif not has_value and not has_reason:
        out.append(f"metric {name}: has neither a value nor a not-applicable reason")
    elif has_reason and not (isinstance(metric.reason, str) and metric.reason.strip()):
        out.append(f"metric {name}: the not-applicable reason is blank")
    elif has_value and not _real(metric.value):
        out.append(f"metric {name}: the value is not a finite number")
    for label, field in (("numerator", metric.numerator), ("denominator", metric.denominator)):
        if field is not None and not _is_int(field):
            out.append(f"metric {name}: {label} is not an integer")
    if not (isinstance(metric.pool, str) and metric.pool.strip()):
        out.append(f"metric {name}: pool is missing")
    if not _is_int(metric.size) or metric.size < 0:
        out.append(f"metric {name}: size is not a count")
    if not (isinstance(metric.source, str) and metric.source.strip()):
        out.append(f"metric {name}: source is missing")
    return out


def _gate_line_ok(line: Any, suffix: str = "") -> bool:
    if suffix:
        if not isinstance(line, str) or not line.endswith(suffix):
            return False
        line = line[: -len(suffix)]
    if not isinstance(line, str) or not line.startswith(GATE_PREFIX):
        return False
    rest = line[len(GATE_PREFIX) :]
    if rest == f"PASS — {GATE_SUFFIX}":
        return True
    head = f"FAIL — {GATE_SUFFIX}"
    if not rest.startswith(head):
        return False
    tail = rest[len(head) :]
    ids = tail[len("; unmet: ") :]
    return tail.startswith("; unmet: ") and bool(ids.strip()) and ";" not in ids


def problems(card: Scorecard, *, gate_suffix: str = "") -> list[str]:
    """Every rule the card breaks, in a fixed order; empty means it may be written."""
    out: list[str] = []
    if card.banner != BANNER:
        out.append(f"banner is not exactly {BANNER!r}")
    if not _is_int(card.seed):
        out.append("seed is not an integer")
    if card.gateway != "fake":
        out.append("gateway must be 'fake' (no live mode is built)")
    if card.plumbing_label != PLUMBING_LABEL:
        out.append("the plumbing label is missing or not exact")
    if not _gate_line_ok(card.gate_line, gate_suffix):
        out.append("the gate line is missing or lacks the plumbing label")
    if card.design_bar != DESIGN_BAR_PARTIAL:
        out.append("design_bar must be the partial-computation line and never claim the bar met")
    if not isinstance(card.delta, tuple) or not card.delta:
        out.append("the delta block is missing")
    names: list[str] = []
    for section in card.sections:
        for metric in section.metrics:
            names.append(metric.name)
            out.extend(_metric_problems(metric))
    for required in REQUIRED_METRICS:
        if required not in names:
            out.append(f"metric {required} is missing")
    if out:
        return out
    body = "\n".join(_lines(card))
    stripped = body.replace(DESIGN_BAR_PARTIAL, "")
    if _MET.search(stripped):
        out.append("the word 'met' appears outside the design-bar line")
    if body.count(PLUMBING_LABEL) != 1:
        out.append("the plumbing label must appear exactly once")
    return out


def _fmt(metric: Metric) -> str:
    num = "-" if metric.numerator is None else str(metric.numerator)
    den = "-" if metric.denominator is None else str(metric.denominator)
    prov = f"[{num}/{den}] pool={metric.pool} n={metric.size} source={metric.source}"
    if metric.value is None:
        head = f"{metric.name}: not applicable: {metric.reason}"
    elif isinstance(metric.value, float):
        head = f"{metric.name}: {metric.value:.4f}"
    else:
        head = f"{metric.name}: {metric.value}"
    extra = f" gate={metric.gate}" if metric.gate else ""
    if metric.bar:
        extra += f" bar={metric.bar}"
    if metric.design:
        extra += f" design={metric.design}"
    return f"  {head} {prov}{extra}"


def _lines(card: Scorecard) -> list[str]:
    out = [
        str(card.banner),
        f"seed: {card.seed}",
        f"gateway: {card.gateway}",
        f"stage: {card.stage}",
        str(card.gate_line),
        f"design_bar: {card.design_bar}",
    ]
    for section in card.sections:
        out.append("")
        out.append(section.title)
        out.extend(_fmt(metric) for metric in section.metrics)
        out.extend(f"  {line}" for line in section.lines)
    out.append("")
    out.append(str(card.plumbing_label))
    out.extend(card.delta)
    return out


def render(card: Scorecard) -> str:
    """The card as text, or `ScorecardRefused` naming every broken rule."""
    found = problems(card)
    if found:
        raise ScorecardRefused(found)
    return "\n".join(_lines(card)) + "\n"


def write(card: Scorecard, stream: TextIO) -> None:
    """Render first, then write once; a refused card writes nothing."""
    stream.write(render(card))


# --- the combined card (`--stage all`): the same rules plus the all-card rules -----------------

ALL_GATE_SUFFIX = "; text answers ungraded"
E2E_METRIC = "end_to_end_code_graded_correct"
E2E_NOTE = "answer text not graded"
TEXT_ANSWERS_PREFIX = "text_answers: ungraded: "
_MISS = re.compile(r"^miss (\S+) (\S+) row (\d+): (\S+) \(([^()]*)\)$")
_HIST = re.compile(r"^label (\S+): (\d+)$")


def _all_lines(card: Scorecard) -> list[str]:
    """The card lines, with the end-to-end note appended to the code-graded figure by name."""
    out = _lines(card)
    return [
        f"{line}; {E2E_NOTE}" if line.lstrip().startswith(f"{E2E_METRIC}: ") else line
        for line in out
    ]


def problems_all(
    card: Scorecard, *, stage_order: tuple[str, ...], labels: tuple[str, ...]
) -> list[str]:
    """`problems` with the suffix gate line, plus the all-card rules. Empty may be written."""
    out = problems(card, gate_suffix=ALL_GATE_SUFFIX)
    if card.stage != "all":
        out.append("the combined card's stage must be 'all'")
    titles = [section.title for section in card.sections]
    wanted = [f"stage: {name}" for name in stage_order]
    for title in wanted:
        if title not in titles:
            out.append(f"section missing: {title}")
    for title in titles:
        if title.startswith("stage: ") and title not in wanted:
            out.append(f"unknown stage section: {title}")
    metrics = [m for section in card.sections for m in section.metrics]
    for metric in metrics:
        if not (isinstance(metric.gate, str) and metric.gate.strip()):
            out.append(f"metric {metric.name}: gate is missing")
    by_name = {m.name: m for m in metrics}
    if E2E_METRIC not in by_name:
        out.append(f"metric {E2E_METRIC} is missing")
    grounded = by_name.get("groundedness")
    if grounded is None or grounded.value is not None or not grounded.reason:
        out.append("groundedness must be not applicable with a reason (no judge is built)")
    lines = [line.strip() for section in card.sections for line in section.lines]
    for line in lines:
        if line.startswith(E2E_METRIC) and not line.endswith(E2E_NOTE):
            out.append(f"an end-to-end line lacks the note {E2E_NOTE!r}")
    texts = [line for line in lines if line.startswith("text_answers:")]
    if len(texts) != 1:
        out.append("there must be exactly one text_answers line")
    elif not texts[0].startswith(TEXT_ANSWERS_PREFIX):
        out.append("the text_answers line must start 'text_answers: ungraded: '")
    misses = 0
    miss_labels: dict[str, int] = {}
    hist: dict[str, int] = {}
    for line in lines:
        if line.startswith("miss "):
            found = _MISS.match(line)
            if found is None:
                out.append(f"malformed miss line: {line}")
                continue
            misses += 1
            label = found.group(4)
            miss_labels[label] = miss_labels.get(label, 0) + 1
            if label not in labels:
                out.append(f"miss line carries a label outside the eight: {label}")
        elif line.startswith("label "):
            found = _HIST.match(line)
            if found is None:
                out.append(f"malformed histogram line: {line}")
                continue
            hist[found.group(1)] = int(found.group(2))
            if found.group(1) not in labels:
                out.append(f"histogram label outside the eight: {found.group(1)}")
    if sum(hist.values()) != misses or hist != miss_labels:
        out.append("the histogram does not match the miss lines")
    return out


def render_all(card: Scorecard, *, stage_order: tuple[str, ...], labels: tuple[str, ...]) -> str:
    found = problems_all(card, stage_order=stage_order, labels=labels)
    if found:
        raise ScorecardRefused(found)
    return "\n".join(_all_lines(card)) + "\n"


def write_all(
    card: Scorecard, stream: TextIO, *, stage_order: tuple[str, ...], labels: tuple[str, ...]
) -> None:
    """Render first, then write once; a refused card writes nothing."""
    stream.write(render_all(card, stage_order=stage_order, labels=labels))
