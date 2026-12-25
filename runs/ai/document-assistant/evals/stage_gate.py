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


def load_stage_gate(
    path: Path,
    floats: Sequence[str],
    ints: Sequence[str],
    texts: Sequence[str],
    text_lists: Sequence[str] = (),
    *,
    optional: Sequence[str] = ("comment",),
) -> dict[str, Any]:
    """Read a gate file and require every listed key, typed; unknown keys are refused."""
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
    known = {*floats, *ints, *texts, *text_lists, "gold_sha256", *optional}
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


def ratio(numerator: int, denominator: int) -> float | None:
    return None if denominator == 0 else numerator / denominator


# --- the card ---------------------------------------------------------------------------------


def render_stage_card(
    stage: str,
    unmet: Sequence[str],
    metrics: Sequence[tuple[str, float | int | None, int | None, int | None, str]],
    lines: Sequence[str] = (),
    plumbing: str = STAGE_PLUMBING_LINE,
) -> str:
    """Banner, stage, verdict, the plumbing line, each unmet name on its own line, the figures.

    A metric is (name, value, numerator, denominator, bar). A value of None is refused: a stage
    card has no not-applicable figure. The text is built whole before anything is written.
    """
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
        out.append(f"  {name}: {shown}{counts}" + (f" bar={bar}" if bar else ""))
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
            match = re.match(r"^  (\w+): (-?[0-9.]+)(?: \[(\d+)/(\d+)\])?(?: bar=(.*))?$", line)
            if match:
                number = float(match.group(2)) if "." in match.group(2) else int(match.group(2))
                parsed["metrics"][match.group(1)] = number
    return parsed
