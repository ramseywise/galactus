"""Aggregate summary of a credit run: never a row, an index or an identifier.

Toolkit-free. Metric names are read directly, not through `getattr` with a default, so a
renamed field fails here and does not reach the summary as a silent null.
"""

from __future__ import annotations

import numpy as np

MLP_NAME = "mlp"
MLP_NOTE = (
    "untuned MLP (fixed configuration); unweighted like every row (class_weight is a no-op "
    "in this harness); split provisional, gate 1b open; read relative to the other rows "
    "only; trains on 85% of each training fold (15% held for early stopping); the other "
    "rows train on all of it"
)
STD_FLOOR = 0.01
"""A fold whose predicted probabilities have a spread below this has collapsed to a constant (stipulated)."""
LEARNING_MARGIN = 0.02
"""PR-AUC a fold must clear its own constant baseline (the fold prevalence) by (stipulated)."""


def learning_from_folds(
    y_folds: list,
    prob_folds: list,
    *,
    diagnostic: dict | None = None,
    max_epochs: int | None = None,
) -> dict:
    """Did the network learn, judged fold by fold and pooled. Pure: arrays in, a dict out.

    A fold fails when its probability std is under `STD_FLOOR` or its PR-AUC is not above
    that fold's constant baseline plus `LEARNING_MARGIN`. One dead fold fails the row. The
    loss curve is carried as information (`diagnostic_*`) and never decides the verdict: a
    constant predictor lowers its validation loss by bias alone.
    """
    from sklearn.metrics import average_precision_score

    fold_pr, fold_std, fold_base = [], [], []
    for y_fold, p_fold in zip(y_folds, prob_folds, strict=True):
        y_arr, p_arr = np.asarray(y_fold), np.asarray(p_fold, dtype=float)
        fold_base.append(float(y_arr.mean()))
        fold_std.append(float(p_arr.std()))
        fold_pr.append(float(average_precision_score(y_arr, p_arr)))

    y_all = np.concatenate([np.asarray(y) for y in y_folds])
    p_all = np.concatenate([np.asarray(p, dtype=float) for p in prob_folds])
    pooled = {
        "pr_auc": float(average_precision_score(y_all, p_all)),
        "prob_std": float(p_all.std()),
        "constant_pr_auc": float(y_all.mean()),
    }
    failing = [
        i + 1
        for i, (pr, sd, base) in enumerate(zip(fold_pr, fold_std, fold_base, strict=True))
        if sd < STD_FLOOR or pr <= base + LEARNING_MARGIN
    ]
    pooled_fails = (
        pooled["prob_std"] < STD_FLOOR
        or pooled["pr_auc"] <= pooled["constant_pr_auc"] + LEARNING_MARGIN
    )
    learning: dict = {
        "status": "no_learning" if (failing or pooled_fails) else "ok",
        "failing_folds": failing,
        "fold_pr_auc": [round(v, 4) for v in fold_pr],
        "fold_prob_std": [round(v, 4) for v in fold_std],
        "fold_constant_pr_auc": [round(v, 4) for v in fold_base],
        "oof_pr_auc": round(pooled["pr_auc"], 4),
        "oof_prob_std": round(pooled["prob_std"], 4),
        "constant_pr_auc": round(pooled["constant_pr_auc"], 4),
        "thresholds": {
            "prob_std_floor": STD_FLOOR,
            "pr_auc_margin": LEARNING_MARGIN,
            "stipulated": True,
        },
        "labels": [],
    }
    if diagnostic:
        learning.update({f"diagnostic_{key}": value for key, value in diagnostic.items()})
        if max_epochs is not None and diagnostic.get("best_epoch") == max_epochs:
            learning["labels"].append("stopped_at_cap: not converged")
    return learning


def _tuning_block(tuning) -> dict:
    return {
        "n_trials": tuning.n_trials,
        "inner_splits": tuning.inner_splits,
        "scoring": tuning.scoring,
        "n_fits": tuning.n_fits,
        "final_params": tuning.final_params,
        "fold_best_params": tuning.fold_best_params,
    }


def summarise(
    result, *, frame: dict[str, object], n_positives: int, mlp_learning: dict | None = None
) -> dict:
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
        if model.name == MLP_NAME:
            entry["tuned"] = False
            entry["note"] = MLP_NOTE
            if model.calibration is None:
                entry["calibration"] = "failed"  # `_calibrate` swallows errors; say so
            if mlp_learning is None:
                entry["status"] = "unchecked"
            else:
                entry["status"] = mlp_learning["status"]
                entry["learning"] = mlp_learning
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
