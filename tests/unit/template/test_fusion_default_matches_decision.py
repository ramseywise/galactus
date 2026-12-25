"""The shipped ``fusion_method`` default must be the method the comparison run selected.

``runs/ai/document-assistant/evals/retrieval_decision.json`` records the outcome of the
retrieval comparison (i, ii or iii); ``rag_agent/settings.py.jinja`` carries the default.
A missing record, an unknown outcome or an unparseable settings line fails, never skips.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
RECORD = REPO / "runs/ai/document-assistant/evals/retrieval_decision.json"
SETTINGS = next(
    (REPO / "template/_scaffold/{{ py_project_root }}").glob(
        "{{ ai_source_root }}/agents/rag_agent/settings.py.jinja"
    ),
    None,
)
LINE = re.compile(
    r'^[ \t]*fusion_method: Literal\["rrf", "blend"\] = "([^"]*)"[ \t]*(?:#.*)?$', re.MULTILINE
)
EXPECTED = {"i": "rrf", "ii": "blend", "iii": "blend"}


def _default_and_text() -> tuple[str, str, int]:
    assert SETTINGS is not None and SETTINGS.is_file(), "rag_agent settings.py.jinja not found"
    text = SETTINGS.read_text(encoding="utf-8")
    matches = list(LINE.finditer(text))
    assert len(matches) == 1, f"expected exactly one fusion_method line, found {len(matches)}"
    return matches[0].group(1), text, matches[0].start()


def _outcome() -> str:
    assert RECORD.is_file(), f"decision record missing: {RECORD}"
    try:
        record = json.loads(RECORD.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise AssertionError(f"decision record is not valid JSON: {exc}") from exc
    outcome = record.get("outcome") if isinstance(record, dict) else None
    assert outcome in EXPECTED, f"unknown outcome {outcome!r}; expected one of {sorted(EXPECTED)}"
    return outcome


def test_default_is_one_of_the_two_methods() -> None:
    default, _, _ = _default_and_text()
    assert default in ("rrf", "blend")


def test_default_matches_recorded_outcome() -> None:
    outcome = _outcome()
    default, _, _ = _default_and_text()
    assert default == EXPECTED[outcome]


def test_unmeasured_default_is_labelled() -> None:
    if _outcome() != "iii":
        return
    _, text, start = _default_and_text()
    line_start = text.rfind("\n", 0, start) + 1
    line_end = text.find("\n", start)
    above = text[:line_start].rstrip("\n").rsplit("\n", 1)[-1]
    here = text[line_start : line_end if line_end != -1 else len(text)]
    assert "default, not measured" in above + here
