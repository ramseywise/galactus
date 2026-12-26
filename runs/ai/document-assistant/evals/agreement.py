"""The labelled-answer agreement set: does one exist, and is it usable? Stdlib only.

Status is one of `absent`, `unreadable`, `insufficient`, `present`. This module never grades
an answer and builds no judge; it only reads the file the design asks for (200 rows, both
labels). A status never raises.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

AGREEMENT_FILE = Path(__file__).resolve().parent / "agreement" / "labelled_answers.json"
MIN_ROWS = 200
LABEL_VALUES = ("good", "bad")
STATUSES = ("absent", "unreadable", "insufficient", "present")


def _row_ok(row: Any) -> bool:
    return (
        isinstance(row, dict)
        and isinstance(row.get("question"), str)
        and isinstance(row.get("answer"), str)
        and row.get("human_label") in LABEL_VALUES
    )


def agreement_rows(path: Path) -> int | None:
    """The number of rows when the file is a readable list of well-formed rows, else None."""
    try:
        data = json.loads(Path(path).read_text("utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, list) or not all(_row_ok(row) for row in data):
        return None
    return len(data)


def agreement_status(path: Path) -> str:
    try:
        if not Path(path).exists():
            return "absent"
        data = json.loads(Path(path).read_text("utf-8"))
    except (OSError, ValueError):
        return "unreadable"
    if not isinstance(data, list) or not all(_row_ok(row) for row in data):
        return "unreadable"
    labels = {row["human_label"] for row in data}
    if len(data) < MIN_ROWS or labels != set(LABEL_VALUES):
        return "insufficient"
    return "present"
