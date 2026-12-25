"""Aggregate summary of a credit run: never a row, an index or an identifier.

Toolkit-free. Metric names are read directly, not through `getattr` with a default, so a
renamed field fails here and does not reach the summary as a silent null.
"""

from __future__ import annotations


def _tuning_block(tuning) -> dict:
    return {
        "n_trials": tuning.n_trials,
        "inner_splits": tuning.inner_splits,
        "scoring": tuning.scoring,
        "n_fits": tuning.n_fits,
        "final_params": tuning.final_params,
        "fold_best_params": tuning.fold_best_params,
    }


def summarise(result, *, frame: dict[str, object], n_positives: int) -> dict:
    """`frame` is the provenance block, so the numbers never travel without their source."""
    plan = result.split_plan
    summary: dict = {
        "frame": frame,
        "n_rows": result.n_rows,
        "n_positives": n_positives,
        "pr_auc_floor": round(n_positives / result.n_rows, 4),
        "n_features": result.n_features,
        "sampling": result.sampling,
        "split": {"kind": plan.kind, "n_splits": plan.n_splits, "provisional": True},
        "open_gates": [
            "1a: cost ratio not set, so no threshold is reported",
            "1b: recurrence and time structure not confirmed, so the split is provisional",
        ],
        "skipped": result.skipped,
        "models": [],
    }
    for model in result.models:
        entry = {
            "name": model.name,
            "is_baseline": model.is_baseline,
            "pr_auc": model.metrics.average_precision,
            "roc_auc": model.metrics.roc_auc,
            "brier": model.metrics.brier,
        }
        if model.calibration is not None:
            entry["calibration"] = {
                "method": model.calibration.method,
                "brier_before": model.calibration.brier_before,
                "brier_after": model.calibration.brier_after,
            }
        if model.tuning is not None:
            entry["tuned"] = True
            entry["tuning"] = _tuning_block(model.tuning)
        summary["models"].append(entry)

    tuned = [m for m in result.models if m.tuning is not None]
    if tuned:
        first = tuned[0].tuning
        summary["tuning"] = {
            "n_trials": first.n_trials,
            "inner_splits": first.inner_splits,
            "scoring": first.scoring,
            "n_fits": sum(m.tuning.n_fits for m in tuned),
        }

    if result.baseline is not None and result.best is not None:
        summary["verdict"] = {
            "baseline": result.baseline.name,
            "best": result.best.name,
            # None means the margin is inside the tie band: no verdict, not a loss.
            "beats_baseline": result.beats_baseline(),
        }
    return summary
