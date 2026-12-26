"""Shared plumbing for the slice-2 stage gates: the typed gate loader, the gold loader, the card.

Stdlib only; it never imports `tests/` and `src/` never imports it. The gate files are owned by
the evaluator, not by the agent: a missing, mistyped or unknown key is `GateUnreadable`, never a
default threshold (repo contract 6).
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

BANNER = "DATA: SYNTHETIC"
STAGE_PLUMBING_LINE = (
    "PLUMBING GATE (model: fake): scripted or rule-based, offline; "
    "a pass proves the plumbing, not live accuracy"
)
DOCUMENTS_FILE = "documents.json"
_HEX64 = re.compile(r"^[0-9a-f]{64}$")


class GateUnreadable(Exception):  # noqa: N818 — reads as the state, like the gateway errors
    """The gate file is missing or malformed: nothing can be gated, so nothing passes."""


class GoldUnreadable(Exception):  # noqa: N818 — reads as the state, like the gateway errors
    def __init__(self, name: str) -> None:
        super().__init__(name)
        self.name = name


class GoldPinMismatch(Exception):  # noqa: N818 — reads as the state, like the gateway errors
    def __init__(self, name: str) -> None:
        super().__init__(name)
        self.name = name


class PoolMismatch(Exception):  # noqa: N818 — reads as the state, like the gateway errors
    """A pool count differs from the gate's."""


def _is_number(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value)


_EXTRA_KINDS = {
    "hex64": lambda value: isinstance(value, str) and bool(_HEX64.match(value)),
    "object": lambda value: isinstance(value, dict) and bool(value),
    "list": lambda value: isinstance(value, list) and bool(value),
}


def load_stage_gate(
    path: Path,
    floats: Sequence[str],
    ints: Sequence[str],
    texts: Sequence[str],
    text_lists: Sequence[str] = (),
    *,
    optional: Sequence[str] = ("comment",),
    extra: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Read a gate file and require every listed key, typed; unknown keys are refused.

    `extra` is a per-stage allow-list of further required keys, name -> kind (`hex64`, `object`,
    `list`). Only a stage that names a key here may carry it; any other key is still refused.
    """
    try:
        gate = json.loads(Path(path).read_text("utf-8"))
    except (OSError, ValueError):
        raise GateUnreadable(str(path)) from None
    if not isinstance(gate, dict):
        raise GateUnreadable("not an object")
    for key in floats:
        if not _is_number(gate.get(key)):
            raise GateUnreadable(key)
    for key in ints:
        value = gate.get(key)
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            raise GateUnreadable(key)
    for key in texts:
        value = gate.get(key)
        if not isinstance(value, str) or not value.strip():
            raise GateUnreadable(key)
    for key in text_lists:
        value = gate.get(key)
        if (
            not isinstance(value, list)
            or not value
            or not all(isinstance(item, str) and item.strip() for item in value)
            or len(set(value)) != len(value)
        ):
            raise GateUnreadable(key)
    pins = gate.get("gold_sha256")
    if not isinstance(pins, dict) or set(pins) != {DOCUMENTS_FILE}:
        raise GateUnreadable("gold_sha256")
    if not isinstance(pins[DOCUMENTS_FILE], str) or not _HEX64.match(pins[DOCUMENTS_FILE]):
        raise GateUnreadable("gold_sha256")
    for key, kind in (extra or {}).items():
        value = gate.get(key)
        if kind not in _EXTRA_KINDS or not _EXTRA_KINDS[kind](value):
            raise GateUnreadable(key)
    known = {*floats, *ints, *texts, *text_lists, "gold_sha256", *optional, *(extra or {})}
    for key in gate:
        if key not in known:
            raise GateUnreadable(f"unknown key: {key}")
    return gate


def load_documents(gold_dir: Path, gate: Mapping[str, Any]) -> list[dict[str, Any]]:
    """`documents.json` rows after the pin is checked."""
    try:
        raw = (Path(gold_dir) / DOCUMENTS_FILE).read_bytes()
    except OSError:
        raise GoldUnreadable(DOCUMENTS_FILE) from None
    if hashlib.sha256(raw).hexdigest() != gate["gold_sha256"][DOCUMENTS_FILE]:
        raise GoldPinMismatch(DOCUMENTS_FILE)
    try:
        docs = json.loads(raw)
    except ValueError:
        raise GoldUnreadable(DOCUMENTS_FILE) from None
    if not isinstance(docs, list) or not all(isinstance(d, dict) for d in docs):
        raise GoldUnreadable(DOCUMENTS_FILE)
    return docs


class CardRefused(Exception):  # noqa: N818 — reads as the state, like the gateway errors
    """A stage card broke its stage's rule; `problems` lists every rule it broke."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems


@dataclass(frozen=True)
class StageRule:
    """What a stage card must carry: required metrics, tags, the labels and the design-bar line."""

    required: tuple[str, ...]
    tags: Mapping[str, str]
    design_bar: str
    plumbing_label: str
    gate_prefix: str
    gate_suffix: str = "not evidence of answer quality"

    def gate_line(self, unmet: Sequence[str]) -> str:
        if not unmet:
            return f"{self.gate_prefix}PASS — {self.gate_suffix}"
        return f"{self.gate_prefix}FAIL — {self.gate_suffix}; unmet: {', '.join(unmet)}"


COMPUTATION_RULE = StageRule(
    required=("figure_exact", "wrong_answers", "answer_rate", "abstain_reasons"),
    tags={"figure_exact": "scripted", "answer_rate": "scripted"},
    design_bar=(
        "computation checked on scripted replies, synthetic data; "
        "real-model behaviour not measured; not claimed met"
    ),
    plumbing_label="PLUMBING CHECK (model: fake, scripted replies): not evidence of answer quality",
    gate_prefix="PLUMBING GATE (model: fake, scripted replies): ",
)
STAGE_RULES: dict[str, StageRule] = {"computation": COMPUTATION_RULE}
_MET = re.compile(r"\bmet\b")


def _rule_problems(
    rule: StageRule,
    unmet: Sequence[str],
    metrics: Sequence[tuple[str, float | int | None, int | None, int | None, str]],
    lines: Sequence[str],
    plumbing: str,
    tags: Mapping[str, str],
) -> list[str]:
    out: list[str] = []
    names = [m[0] for m in metrics]
    for required in rule.required:
        if required not in names:
            out.append(f"metric {required} is missing")
    for name, tag in rule.tags.items():
        if name in names and tags.get(name) != tag:
            out.append(f"metric {name} lacks the tag [{tag}]")
    if plumbing != rule.gate_line(unmet):
        out.append("the gate line is missing, not exact, or disagrees with the unmet list")
    if list(lines).count(rule.plumbing_label) != 1:
        out.append("the plumbing label must appear exactly once")
    if list(lines).count(rule.design_bar) != 1:
        out.append("the design-bar line is missing or not the stage's own line")
    rest = [line for line in lines if line != rule.design_bar]
    if _MET.search("\n".join([plumbing, *rest])):
        out.append("the word 'met' appears outside the design-bar line")
    return out


def ratio(numerator: int, denominator: int) -> float | None:
    return None if denominator == 0 else numerator / denominator


# --- the card ---------------------------------------------------------------------------------


def render_stage_card(
    stage: str,
    unmet: Sequence[str],
    metrics: Sequence[tuple[str, float | int | None, int | None, int | None, str]],
    lines: Sequence[str] = (),
    plumbing: str = STAGE_PLUMBING_LINE,
    tags: Mapping[str, str] | None = None,
) -> str:
    """Banner, stage, verdict, the plumbing line, each unmet name on its own line, the figures.

    A metric is (name, value, numerator, denominator, bar). A value of None is refused: a stage
    card has no not-applicable figure. The text is built whole before anything is written.
    `tags` (additive, default none) puts ` [tag]` after a named metric's counts.
    """
    rule = STAGE_RULES.get(stage)
    if rule is not None:
        found = _rule_problems(rule, unmet, metrics, lines, plumbing, tags or {})
        if found:
            raise CardRefused(found)
    out = [
        BANNER,
        "seed: 0",
        "gateway: fake",
        f"stage: {stage}",
        f"gate: {'PASS' if not unmet else 'FAIL'}",
        plumbing,
    ]
    out.extend(f"unmet: {name}" for name in unmet)
    out.append("")
    for name, value, num, den, bar in metrics:
        if not _is_number(value):
            raise ValueError(f"metric {name} has no finite value")
        shown = f"{value:.4f}" if isinstance(value, float) else str(value)
        counts = "" if num is None or den is None else f" [{num}/{den}]"
        tag = f" [{tags[name]}]" if tags and name in tags else ""
        out.append(f"  {name}: {shown}{counts}{tag}" + (f" bar={bar}" if bar else ""))
    out.extend(f"  {line}" for line in lines)
    return "\n".join(out) + "\n"


def parse_stage_card(text: str) -> dict[str, Any]:
    """The inverse of `render_stage_card` for the fields a reader acts on."""
    lines = text.splitlines()
    parsed: dict[str, Any] = {"banner": lines[0], "metrics": {}, "unmet": []}
    for line in lines[1:]:
        if line.startswith("stage: "):
            parsed["stage"] = line[len("stage: ") :]
        elif line.startswith("gate: "):
            parsed["gate"] = line[len("gate: ") :]
        elif line.startswith("unmet: "):
            parsed["unmet"].append(line[len("unmet: ") :])
        elif line.startswith("PLUMBING GATE"):
            parsed["plumbing"] = line
        else:
            match = re.match(
                r"^  (\w+): (-?[0-9.]+)(?: \[(\d+)/(\d+)\])?(?: \[\w+\])?(?: bar=(.*))?$", line
            )
            if match:
                number = float(match.group(2)) if "." in match.group(2) else int(match.group(2))
                parsed["metrics"][match.group(1)] = number
    return parsed
