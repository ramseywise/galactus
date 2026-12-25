"""Judge-vs-human calibration: how far an LLM judge agrees with a file of human labels.

Distinct from ``calibration.py``, which pairs the free heuristic with the judge and reads
no human label. Here the reference is a person.

Label file, one JSON object per line::

    {"id": "int-001", "metric": "intent", "is_correct": true,
     "labeler": "ana", "labeled_at": "2026-12-25", "synthetic": false}

``is_correct`` is the value the metric's ``is_correct`` should have for that interaction.
``id`` is the interaction id. A file that carries a ``label`` key is refused.

Labels join graded rows on ``row["interaction"]["id"]`` == ``grade["interaction_id"]`` for
the grade whose ``grader == "judge"`` and whose ``metric`` matches. A label whose
interaction is absent counts in ``unmatched_labels``; an interaction with no judge grade
counts in ``judge_errors`` and is excluded from n, never scored as disagreement.

    python -m evals.pipelines.label_calibration --labels data/evals/human_labels_sample.jsonl

Exit status is non-zero when the label file is missing or any metric ends with n == 0.
The sample file is synthetic: it tests the plumbing and is not a measurement.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from evals.metrics.agreement import Agreement, agreement

DEFAULT_GRADED_PATH = (
    Path(__file__).resolve().parent.parent / "reports" / "output" / "interactions_graded.jsonl"
)
DEFAULT_LABELS_PATH = Path("data/evals/human_labels_sample.jsonl")


@dataclass(frozen=True)
class MetricAgreement:
    metric: str
    n: int
    unmatched_labels: int
    judge_errors: int
    synthetic: bool
    stats: Agreement | None  # None when n == 0


def load_labels(path: Path) -> list[dict[str, Any]]:
    """Read and validate a label file; raise ValueError on any malformed row."""
    labels: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        row = json.loads(line)
        where = f"{path}:{lineno}"
        if "label" in row:
            raise ValueError(f"{where}: key 'label' is refused; name the field 'is_correct'")
        for key in ("id", "metric"):
            if not isinstance(row.get(key), str) or not row[key]:
                raise ValueError(f"{where}: '{key}' must be a non-empty string")
        if not isinstance(row.get("is_correct"), bool):
            raise ValueError(f"{where}: 'is_correct' must be a JSON boolean")
        key = (row["id"], row["metric"])
        if key in seen:
            raise ValueError(f"{where}: duplicate label for {key}")
        seen.add(key)
        row["synthetic"] = bool(row.get("synthetic", False))
        labels.append(row)
    return labels


def label_calibrate(
    labels: list[dict[str, Any]], graded_rows: list[dict[str, Any]]
) -> dict[str, MetricAgreement]:
    """Per-metric agreement of the judge with the human label."""
    judge_by_key: dict[tuple[str, str], bool] = {}
    interaction_ids: set[str] = set()
    for row in graded_rows:
        iid = row["interaction"]["id"]
        interaction_ids.add(iid)
        for grade in row.get("grades", []):
            if grade.get("grader") == "judge" and grade.get("interaction_id") == iid:
                judge_by_key[(iid, grade["metric"])] = bool(grade["is_correct"])

    pairs: dict[str, list[tuple[bool, bool]]] = {}
    unmatched: dict[str, int] = {}
    errors: dict[str, int] = {}
    synthetic: dict[str, bool] = {}
    for label in labels:
        metric = label["metric"]
        pairs.setdefault(metric, [])
        unmatched.setdefault(metric, 0)
        errors.setdefault(metric, 0)
        synthetic.setdefault(metric, False)
        if label["id"] not in interaction_ids:
            unmatched[metric] += 1
            continue
        judged = judge_by_key.get((label["id"], metric))
        if judged is None:
            errors[metric] += 1
            continue
        pairs[metric].append((label["is_correct"], judged))
        synthetic[metric] = synthetic[metric] or bool(label.get("synthetic"))

    return {
        metric: MetricAgreement(
            metric=metric,
            n=len(p),
            unmatched_labels=unmatched[metric],
            judge_errors=errors[metric],
            synthetic=synthetic[metric],
            stats=agreement(p),
        )
        for metric, p in sorted(pairs.items())
    }


def _fmt(x: float | None) -> str:
    return "n/a" if x is None else f"{x:.3f}"


def _ci(ci: tuple[float, float] | None) -> str:
    return "n/a" if ci is None else f"[{ci[0]:.3f}, {ci[1]:.3f}]"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m evals.pipelines.label_calibration")
    parser.add_argument("--labels", type=Path, default=DEFAULT_LABELS_PATH)
    parser.add_argument("--input", type=Path, default=DEFAULT_GRADED_PATH)
    args = parser.parse_args(argv)

    if not args.labels.exists():
        print(f"error: no label file at '{args.labels}'.", file=sys.stderr)
        return 1
    if not args.input.exists():
        print(
            f"error: no graded file at '{args.input}'. Run `make eval-grade` with "
            "ANTHROPIC_API_KEY set so judge grades exist.",
            file=sys.stderr,
        )
        return 1

    try:
        labels = load_labels(args.labels)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    rows = [json.loads(x) for x in args.input.read_text(encoding="utf-8").splitlines() if x.strip()]
    results = label_calibrate(labels, rows)
    if not results:
        print("error: the label file holds no labels.", file=sys.stderr)
        return 1

    if any(r.synthetic for r in results.values()):
        print("SYNTHETIC LABELS, not a measurement")
    failed = False
    for metric, r in results.items():
        tail = f"n={r.n} judge_errors={r.judge_errors} unmatched_labels={r.unmatched_labels}"
        if r.n == 0 or r.stats is None:
            failed = True
            print(f"{metric}: no pairs, nothing scored ({tail})", file=sys.stderr)
            continue
        s = r.stats
        print(
            f"{metric}: agreement={_fmt(s.observed)} ci={_ci(s.observed_ci)} "
            f"kappa={_fmt(s.kappa)} ci={_ci(s.kappa_ci)} tpr={_fmt(s.tpr)} tnr={_fmt(s.tnr)} ({tail})"
        )
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
