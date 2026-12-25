"""Aggregate summary of a classification result — never a row, an index, or an identifier.

Toolkit-free: consumes the result object structurally (`getattr` over metric fields), so
it imports nothing from `ml.*` and is unit-testable without the toolkit.
"""

from __future__ import annotations

from pathlib import Path

from frame import COST_FN, COST_FP, COST_REVIEW


def summarise(result, *, out: Path) -> dict:
    """Aggregates only — never a row, an index, or an identifier."""
    baseline = result.baseline
    best = result.best

    summary = {
        "n_rows": result.n_rows,
        "n_features": result.n_features,
        "sampling": result.sampling,
        "class_balance": result.class_balance,
        "split": {
            "kind": result.split_plan.kind if result.split_plan else None,
            "n_splits": result.split_plan.n_splits if result.split_plan else None,
        },
        "skipped": result.skipped,
        "beats_baseline": result.beats_baseline(),
        "models": [],
        "report": str(out),
    }

    for model in result.models:
        entry = {
            "name": model.name,
            "is_baseline": model.is_baseline,
            "pr_auc": getattr(model.metrics, "average_precision", None),
            "roc_auc": getattr(model.metrics, "roc_auc", None),
            "brier": getattr(model.metrics, "brier_score", None),
            "fit_seconds": round(model.fit_seconds, 1),
        }
        if model.calibration is not None:
            entry["calibration"] = {
                "method": getattr(model.calibration, "method", None),
                "brier_before": getattr(model.calibration, "brier_before", None),
                "brier_after": getattr(model.calibration, "brier_after", None),
                "ece_before": getattr(model.calibration, "ece_before", None),
                "ece_after": getattr(model.calibration, "ece_after", None),
            }
        if model.threshold is not None:
            entry["threshold"] = {
                "value": round(model.threshold.threshold, 4),
                "precision": round(model.threshold.precision, 4),
                "recall": round(model.threshold.recall, 4),
                "n_flagged": model.threshold.n_flagged,
                "expected_cost": model.threshold.expected_cost,
                "cost_at_default": model.threshold.cost_at_default,
                "savings_vs_default": model.threshold.savings_vs_default,
                "STIPULATED_COSTS": _stipulated(),
                # Read from the result, not typed: False on the toolkit path, where each
                # fold's cut is chosen on the other folds and scored on its own.
                "in_sample": model.threshold.in_sample,
                "n_folds": len(model.threshold.fold_thresholds),
                # The reported cost is out of fold; the one printed deployable threshold is
                # chosen on all rows, so in_sample=False is not read as covering it.
                "deployable_threshold_selected_on": "all rows",
            }
        if getattr(model, "decision_band", None) is not None:
            entry["decision_band"] = _band_block(model.decision_band)
        if getattr(model, "error_slices", None) is not None:
            entry["error_slices"] = _slice_block(model.error_slices)
        summary["models"].append(entry)

    # Requested outputs that were not produced, never silently dropped.
    summary["not_produced"] = list(getattr(result, "not_produced", []) or [])

    # The question the plan's Done-when actually asks. Recorded either way: "the honest
    # finding is recorded that it does not" is a pass, not a failure.
    if baseline is not None and best is not None:
        summary["verdict"] = {
            "baseline": baseline.name,
            "best": best.name,
            "baseline_pr_auc": getattr(baseline.metrics, "average_precision", None),
            "best_pr_auc": getattr(best.metrics, "average_precision", None),
        }
    return summary


def _stipulated() -> dict:
    return {"cost_fp": COST_FP, "cost_fn": COST_FN, "cost_review": COST_REVIEW}


def _band_block(band) -> dict:
    """Aggregates only: three bands, a handful of pairs, a 7-point sweep. Counts are ints."""
    return {
        "automate_threshold": round(float(band.automate_threshold), 6),
        "reject_threshold": round(float(band.reject_threshold), 6),
        "pair_selected_on": band.pair_selected_on,
        "costs_measured_on": band.costs_measured_on,
        "fold_pairs": [[round(float(a), 6), round(float(b), 6)] for a, b in band.fold_pairs],
        "bands": [
            {
                "name": b.name,
                "n": int(b.n),
                "share": round(float(b.share), 6),
                "n_positive": int(b.n_positive),
                "cost": float(b.cost),
            }
            for b in band.bands
        ],
        "total_cost": float(band.total_cost),
        "single_threshold_cost": float(band.single_threshold_cost),
        "selection_cost": float(band.selection_cost),
        "n_candidates": int(band.n_candidates),
        "unstable": bool(band.unstable),
        "empty_by_cost": bool(band.empty_by_cost),
        "reviewer_assumption": band.reviewer_assumption,
        "caveat": band.caveat,
        "STIPULATED_COSTS": _stipulated(),
        "sweep": [
            {
                "review_cost": float(p.review_cost),
                "automate_threshold": round(float(p.automate_threshold), 6),
                "reject_threshold": round(float(p.reject_threshold), 6),
                "review_share": round(float(p.review_share), 6),
                "total_cost": float(p.total_cost),
            }
            for p in band.sweep
        ],
    }


def _slice_block(table) -> dict:
    """The ten worst rankable slices with their counts; thin slices as a number only."""
    worst = [
        {
            "column": r.column,
            "level": r.level,
            "n": int(r.n),
            "n_positive": int(r.n_positive),
            "fpr": r.fpr,
            "fnr": r.fnr,
            "cost_per_row": r.cost_per_row,
            "share_of_cost": r.share_of_cost,
        }
        for r in table.ranked()[:10]
    ]
    return {
        "worst": worst,
        "n_compared": int(table.n_compared),
        "n_low_count": len(table.low_count_rows()),
        "min_count": int(table.min_count),
        "total_cost": float(table.total_cost),
        "skipped": dict(table.skipped),
    }
