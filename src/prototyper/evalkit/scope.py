"""Component-count grader (plan D7, corrected by A7). No model judge runs here."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Literal, NoReturn

from prototyper.sections import _HEADING, track_fence

BANDS: dict[str, int] = {"very_small": 3, "small": 5, "moderate": 8}  # provisional


class NoHarnessTable(LookupError):
    """No constraint table under ``## Harness``; never reported as a count of zero."""


class NotRunInDryRun(RuntimeError):
    def __init__(self, reason: str = "dry run"):
        super().__init__(f"not run (reason: {reason})")
        self.reason = reason


def _cells(line: str) -> list[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def _is_separator(line: str) -> bool:
    cells = _cells(line)
    return bool(cells) and all(c and set(c) <= set("-: ") for c in cells)


def _harness_lines(markdown: str) -> list[str]:
    lines = markdown.splitlines()
    fence = None
    start = None
    out: list[str] = []
    for line in lines:
        fence, is_fence = track_fence(line, fence)
        if is_fence or fence is not None:
            if start is not None:
                out.append("")  # a fenced line is never table content
            continue
        h = _HEADING.match(line)
        if h and len(h.group(1)) <= 2:
            if start is not None:
                break
            if len(h.group(1)) == 2 and h.group(2).strip() == "Harness":
                start = True
            continue
        if start is not None:
            out.append(line)
    if start is None:
        raise NoHarnessTable("no '## Harness' heading")
    return out


def count_components(markdown: str) -> int:
    """Data rows of the first table under ``## Harness`` headed by Constraint and Layer."""
    lines = _harness_lines(markdown)
    i = 0
    while i < len(lines) - 1:
        line = lines[i]
        if line.lstrip().startswith("|") and _is_separator(lines[i + 1]):
            head = " ".join(_cells(line)).lower()
            if "constraint" in head and "layer" in head:
                n = 0
                for row in lines[i + 2 :]:
                    if not row.lstrip().startswith("|"):
                        break
                    n += 1
                return n
        i += 1
    raise NoHarnessTable("no table with 'Constraint' and 'Layer' columns under '## Harness'")


def scope_fit(count: int, band: str) -> Literal["in_band", "over", "under"]:
    """``in_band`` means ``count <= BANDS[band]``; ``under`` (an empty design) is only reported."""
    if count > BANDS[band]:
        return "over"
    return "in_band" if count >= 1 else "under"


def declared_count(components: Sequence[object]) -> int:
    return len(components)


def scope_judge(*_args: object, **_kwargs: object) -> NoReturn:
    raise NotRunInDryRun("dry run")
