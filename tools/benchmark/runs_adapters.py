"""Read a run's own eval summary into a `run_eval` benchmark record.

    uv run python -m tools.benchmark.runs_adapters <ai|ml>/<run directory>

Every directory under `runs/ai` and `runs/ml` has either a wrapper here or an entry with a
reason in `gaps.json`, never both; `tests/test_every_run.py` holds that. A wrapper exists only
for a run with a live summary, and no run has one today, so `WRAPPERS` is empty.

A wrapper only names fields; `read_summary` applies the rules to all of them. The denominator
must be a count above 0, because a rate over nothing can print as 0.0. `source` comes from the
summary, and a summary that does not say is scripted, which is refused. A rate is the printed
percentage with at most one decimal, stored times ten. When the record cannot be written the
command exits 2 with the run and the reason. It reads existing output only: it runs no eval,
calls no model and never edits `gaps.json`.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from tools.benchmark import reasons
from tools.benchmark.record import (
    DEFAULT_OUT_DIR,
    SOURCE_LIVE,
    SOURCE_SCRIPTED,
    write_run_eval_record,
)

RUNS_ROOT = Path(__file__).resolve().parents[2] / "runs"
GAPS_FILE = Path(__file__).resolve().parent / "gaps.json"
PERMILLE_SUFFIX = "_permille"
_GROUPS = ("ai", "ml")
_MISSING = object()


class RunRefusedError(Exception):
    """No record was written; the message is the reason."""


@dataclass(frozen=True)
class Wrapper:
    """Where one run's numbers are. Fields are dotted paths into the summary object."""

    run: str  # "ai/<directory>" or "ml/<directory>"
    summary_glob: str  # relative to the run directory; must match exactly one file
    source_field: str  # holds "live" or "scripted"
    denominator_field: str  # the count the headline is a rate over
    headline: str
    fields: Mapping[str, str]  # metric name -> field; a `_permille` name reads a percentage
    fixture: str  # file in tests/fixtures, copied from a live summary


WRAPPERS: tuple[Wrapper, ...] = ()


def _lookup(summary: Mapping[str, Any], field: str) -> Any:
    value: Any = summary
    for part in field.split("."):
        if not isinstance(value, Mapping) or part not in value:
            return _MISSING
        value = value[part]
    return value


def _count(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def permille(value: Any) -> int | None:
    """A printed percentage times ten, exact (66.7 gives 667), or None when it is not one.

    Refused: a non-number, more than one decimal, and anything outside 0 to 100. A fraction
    with one decimal (0.5 for 50%) looks like a percentage and cannot be told apart here, so a
    wrapper must point at a percentage field.
    """
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    if not 0 <= value <= 100:  # also refuses NaN and the infinities
        return None
    scaled = Decimal(str(value)) * 10
    return int(scaled) if scaled == scaled.to_integral_value() else None


def _unreadable(detail: str) -> RunRefusedError:
    return RunRefusedError(f"{reasons.RUN_OUTPUT_UNREADABLE}: {detail}")


def read_summary(wrapper: Wrapper, summary: Any) -> tuple[dict[str, int], dict[str, str]]:
    """`(metrics, not_applicable)` from one parsed summary, or RunRefusedError."""
    if not isinstance(summary, Mapping):
        raise _unreadable("the summary is not an object")
    source = _lookup(summary, wrapper.source_field)
    if source is _MISSING or source == SOURCE_SCRIPTED:
        raise RunRefusedError("source is scripted, or the summary does not say: not an eval")
    if source != SOURCE_LIVE:
        raise _unreadable(f"{wrapper.source_field} is neither live nor scripted")
    if not _count(_lookup(summary, wrapper.denominator_field)):
        raise _unreadable(f"the denominator {wrapper.denominator_field} is missing or 0")
    metrics: dict[str, int] = {}
    not_applicable: dict[str, str] = {}
    for name, field in wrapper.fields.items():
        raw = _lookup(summary, field)
        value = permille(raw) if name.endswith(PERMILLE_SUFFIX) else _count(raw)
        if value is None:
            not_applicable[name] = reasons.RUN_OUTPUT_UNREADABLE
        else:
            metrics[name] = value
    if wrapper.headline not in metrics:
        raise _unreadable(f"the headline {wrapper.headline} has no usable number")
    return metrics, not_applicable


def write_run(
    wrapper: Wrapper, *, runs_root: Path = RUNS_ROOT, out_dir: Path = DEFAULT_OUT_DIR
) -> Path:
    """Read the run's one summary file and write its record; RunRefusedError writes nothing."""
    found = sorted(p for p in (runs_root / wrapper.run).glob(wrapper.summary_glob) if p.is_file())
    if len(found) != 1:
        raise _unreadable(f"{len(found)} files match {wrapper.summary_glob}, expected 1")
    try:
        with found[0].open(encoding="utf-8") as handle:
            mtime = datetime.fromtimestamp(os.fstat(handle.fileno()).st_mtime, UTC)
            summary = json.load(handle)
    except (OSError, ValueError, RecursionError):
        raise _unreadable("the summary file is not readable as JSON") from None
    metrics, not_applicable = read_summary(wrapper, summary)
    slug = wrapper.run.replace("/", "-").replace(" ", "-")
    try:
        return write_run_eval_record(
            f"run-eval-{slug}-{mtime:%Y%m%dT%H%M%SZ}",
            run=wrapper.run,
            source=SOURCE_LIVE,
            source_file=found[0].relative_to(runs_root.parent).as_posix(),
            source_mtime=mtime,
            headline_metric=wrapper.headline,
            metric_names=list(wrapper.fields),
            metrics=metrics,
            not_applicable=not_applicable,
            out_dir=out_dir,
        )
    except (OSError, ValueError) as exc:
        raise RunRefusedError(str(exc)) from exc


def load_gaps(path: Path = GAPS_FILE) -> dict[str, str]:
    gaps = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(gaps, dict) or not all(
        isinstance(reason, str) and reason.strip() for reason in gaps.values()
    ):
        raise ValueError(f"{path.name} must map each run to a non-empty reason")
    return gaps


def run_directories(runs_root: Path = RUNS_ROOT) -> set[str]:
    """`ai/<name>` and `ml/<name>` for each immediate subdirectory; loose files are not runs."""
    return {
        f"{group}/{path.name}"
        for group in _GROUPS
        if (runs_root / group).is_dir()  # a missing group shows as its listed runs being gone
        for path in (runs_root / group).iterdir()
        if path.is_dir() and not path.name.startswith(("_", "."))
    }


def coverage_problems(
    runs_root: Path, wrappers: Sequence[Wrapper], gaps: Mapping[str, str]
) -> list[str]:
    """One line per run that is not in exactly one of the two lists, or is in one but gone."""
    real, wrapped, listed = run_directories(runs_root), {w.run for w in wrappers}, set(gaps)
    return [
        *(f"{run}: no wrapper and no gaps.json entry" for run in sorted(real - wrapped - listed)),
        *(f"{run}: in both the wrappers and gaps.json" for run in sorted(wrapped & listed)),
        *(f"{run}: listed, but no such directory" for run in sorted((wrapped | listed) - real)),
    ]


def main(
    argv: list[str] | None = None,
    *,
    wrappers: Sequence[Wrapper] = WRAPPERS,
    runs_root: Path = RUNS_ROOT,
    out_dir: Path = DEFAULT_OUT_DIR,
) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m tools.benchmark.runs_adapters",
        description="Write one run_eval record from a run's existing live summary.",
    )
    parser.add_argument("run", help="ai/<directory> or ml/<directory>")
    run = parser.parse_args(argv).run
    try:
        wrapper = next((w for w in wrappers if w.run == run), None)
        if wrapper is None:
            try:
                gap = load_gaps().get(run)
            except (OSError, ValueError):
                gap = "gaps.json is not readable"
            raise RunRefusedError(f"no wrapper ({gap or 'and no gaps.json entry'})")
        path = write_run(wrapper, runs_root=runs_root, out_dir=out_dir)
    except RunRefusedError as exc:
        print(f"{run}: no record written: {exc}", file=sys.stderr)
        return 2
    print(f"wrote {path.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
