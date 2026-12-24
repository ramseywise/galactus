"""Score a review's findings against the seeded-defect key, which lives outside the checkout.

    key = load_key()                         # reads GALACTUS_BENCH_HIDDEN: seed_key.json + salt
    result = score(findings, key, dispatch)  # {caught, n, by_dimension, unmatched, missed_ids}

Stated limits, not enforced:
- A review that did not run is not a review that caught nothing: an empty dispatch, no completed
  reporter, or any `failed`, `dropped` or `skipped` entry gives `REVIEW_INCOMPLETE` and no
  counts. A legitimately skipped reporter therefore also makes the run unscorable.
- Matching is deterministic and order-independent, not a maximum matching: findings are sorted,
  seeds are taken in key order, each seed takes the first unmatched qualifying finding, a seed is
  caught at most once and a finding catches at most one seed.
- A completed reporter with no findings reads as what `compute_verdict` returns; the scorer does
  not measure whether it read anything.
- `MAX_FINDING_SPAN` and `DEFAULT_REVIEW_REPEATS` are defaults, not measured.

The key holds file names and line numbers, so no result, repr or exception here carries them.
"""

from __future__ import annotations

import json
import statistics
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from review.models import MergeDecision, ReporterDispatchEntry, ReviewFinding
from review.verdict import compute_verdict
from tools.benchmark import reasons
from tools.benchmark.harness import MIN_SALT_BYTES, SALT_NAME, read_hidden, salted_id
from tools.benchmark.seed import KEY_NAME, SeedError, checked_hidden

MAX_FINDING_SPAN = 40
DEFAULT_REVIEW_REPEATS = 3
_INCOMPLETE = frozenset({"failed", "dropped", "skipped"})


@dataclass(frozen=True)
class SeedEntry:
    name: str = field(repr=False)
    file: str = field(repr=False)
    start_line: int = field(repr=False)
    end_line: int = field(repr=False)
    dimension: str = field(repr=False)


@dataclass(frozen=True)
class SeedKey:
    seeds: tuple[SeedEntry, ...] = field(repr=False)
    salt: bytes = field(repr=False)


def load_key(hidden: str | Path | None = None) -> SeedKey | None:
    """The key and salt, or None when either cannot be read or the salt is under 16 bytes."""
    if hidden is None:
        read = read_hidden()
        if read is None:
            return None
        directory, salt = read
    else:
        try:
            directory = checked_hidden(hidden)
            salt = (directory / SALT_NAME).read_bytes()
        except (SeedError, OSError):
            return None
        if len(salt) < MIN_SALT_BYTES:
            return None
    try:
        raw = json.loads((directory / KEY_NAME).read_text(encoding="utf-8"))
        seeds = tuple(
            SeedEntry(
                s["name"], s["file"], int(s["start_line"]), int(s["end_line"]), s["dimension"]
            )
            for s in raw["seeds"]
        )
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return SeedKey(seeds, salt)


def _incomplete(dispatch: list[ReporterDispatchEntry]) -> bool:
    if not dispatch or not any(e.status == "completed" for e in dispatch):
        return True
    return any(e.status in _INCOMPLETE for e in dispatch)


def _candidates(findings: list[ReviewFinding]):
    """(findings in sorted order, usable candidates sorted).

    A candidate is (file, start, end, dimension, finding position); a file entry with no start
    line or an out-of-range span is dropped.
    """
    ordered = sorted(findings, key=lambda f: f.model_dump_json())
    out: list[tuple[str, int, int, str, int]] = []
    for pos, finding in enumerate(ordered):
        for loc in finding.location.files:
            if loc.start_line is None:
                continue
            end = loc.end_line if loc.end_line is not None else loc.start_line
            if end < loc.start_line or end - loc.start_line + 1 > MAX_FINDING_SPAN:
                continue
            out.append((loc.path, loc.start_line, end, finding.reporter.value, pos))
    return ordered, sorted(out)


def score(
    findings: list[ReviewFinding],
    key: SeedKey | None,
    dispatch: list[ReporterDispatchEntry],
) -> dict[str, Any]:
    """`{caught, n, by_dimension, unmatched, missed_ids}`, or `{"reason": ...}` with no counts."""
    if key is None:
        return {"reason": reasons.HIDDEN_TESTS_NOT_READABLE}
    if not key.seeds:
        return {"reason": reasons.SEEDS_EMPTY}
    if _incomplete(dispatch):
        return {"reason": reasons.REVIEW_INCOMPLETE}

    ordered, candidates = _candidates(findings)
    consumed: set[int] = set()
    caught_names: set[str] = set()
    for seed in key.seeds:
        for file, start, end, dimension, pos in candidates:
            if (
                pos not in consumed
                and file == seed.file
                and dimension == seed.dimension
                and start <= seed.end_line
                and end >= seed.start_line
            ):
                consumed.add(pos)
                caught_names.add(seed.name)
                break

    by_dimension: dict[str, dict[str, int]] = {}
    for seed in key.seeds:
        cell = by_dimension.setdefault(seed.dimension, {"caught": 0, "n": 0})
        cell["n"] += 1
        cell["caught"] += seed.name in caught_names
    unmatched: dict[str, int] = {}
    for pos, finding in enumerate(ordered):
        if pos not in consumed:
            unmatched[finding.reporter.value] = unmatched.get(finding.reporter.value, 0) + 1
    missed = sorted(
        salted_id("seed", s.name, key.salt) for s in key.seeds if s.name not in caught_names
    )
    return {
        "caught": len(caught_names),
        "n": len(key.seeds),
        "by_dimension": dict(sorted(by_dimension.items())),
        "unmatched": dict(sorted(unmatched.items())),
        "missed_ids": missed,
    }


def verdict_for(
    findings: list[ReviewFinding],
    dispatch: list[ReporterDispatchEntry],
    injection_hits: list[dict],
    validation_failures: int = 0,
) -> MergeDecision:
    """`compute_verdict`, with a `skipped` reporter treated like a `failed` one."""
    if not dispatch or not any(e.status == "completed" for e in dispatch):
        return MergeDecision.INSUFFICIENT_CONTEXT
    treated = [
        e.model_copy(update={"status": "failed"}) if e.status == "skipped" else e for e in dispatch
    ]
    return compute_verdict(findings, treated, injection_hits, validation_failures)


def aggregate(runs: list[dict[str, Any]]) -> dict[str, Any]:
    """`{runs, caught_min, caught_max, caught_median, unmatched_min, unmatched_max}`.

    One run is `runs == 1`, never a rate. Empty input, or a reason-only result among the runs,
    raises ValueError.
    """
    if not runs:
        raise ValueError("no runs to aggregate")
    if any("reason" in r or "caught" not in r for r in runs):
        raise ValueError("a run without counts cannot be aggregated")
    caught = [r["caught"] for r in runs]
    unmatched = [sum(r["unmatched"].values()) for r in runs]
    return {
        "runs": len(runs),
        "caught_min": min(caught),
        "caught_max": max(caught),
        "caught_median": statistics.median(caught),
        "unmatched_min": min(unmatched),
        "unmatched_max": max(unmatched),
    }
