"""In-memory `RunRecord` for the credit run. Persistence is `runs/_shared/parity.py`'s job."""

from __future__ import annotations

from experiments.fingerprint import fingerprint_frame
from experiments.provenance import capture_code_state
from experiments.record import ExecutionConfig, RunRecord

from credit_frame import (
    CONSIDERED_AND_KEPT,
    IDENTIFIER_COLUMNS,
    LEAKAGE_COLUMNS,
    NOMINAL_COLUMNS,
    TARGET,
    provenance,
)
from runs._shared.parity import GALACTUS_ROOT, toolkit_code_state


def assemble_credit_record(
    result,
    fitted_df,
    *,
    seed: int,
    n_splits: int,
    dry_run: bool,
    cost_fp: float | None,
    cost_fn: float | None,
    tune: bool = False,
    tune_trials: int | None = None,
) -> RunRecord:
    """`fitted_df` is the frame exactly as handed to `run_classification`; the costs are
    the ones handed to it too, so the record cannot say "withheld" over a run that
    chose a threshold."""
    if cost_fp is None or cost_fn is None:
        costs: object = "withheld: gate 1a has a direction (FN > FP) but no ratio"
    else:
        costs = {"cost_fp": cost_fp, "cost_fn": cost_fn}
    resolved_config: dict[str, object] = {
        "target": TARGET,
        "output": "binary",
        "sampling": result.sampling,
        "calibrate": True,
        "n_splits": n_splits,
        "dry_run": dry_run,
        "tune": tune,
        "tune_trials": tune_trials if tune else None,
        "data": "synthetic:raw_frame" if dry_run else provenance(),
        "identifier_columns": IDENTIFIER_COLUMNS,
        "leakage_columns": LEAKAGE_COLUMNS,
        "considered_and_kept": CONSIDERED_AND_KEPT,
        "nominal_columns": NOMINAL_COLUMNS,
        "costs": costs,
        "models_run": [m.name for m in result.models],
        "toolkit": toolkit_code_state(),
    }
    metrics: dict[str, float] = {"prevalence_floor": float(fitted_df[TARGET].mean())}
    for model in result.models:
        for suffix, value in (
            ("pr_auc", model.metrics.average_precision),
            ("roc_auc", model.metrics.roc_auc),
            ("brier", model.metrics.brier),
        ):
            if value is not None:
                metrics[f"{model.name}_{suffix}"] = float(value)

    plan = result.split_plan
    return RunRecord(
        code=capture_code_state(repo=GALACTUS_ROOT),
        data=fingerprint_frame(fitted_df),
        execution=ExecutionConfig(
            seed=seed,
            resolved_config=resolved_config,
            folds=f"kind={plan.kind} n_splits={plan.n_splits} reason={plan.reason}",
        ),
        metrics=metrics,
        headline_metric=f"{result.baseline.name}_pr_auc",
        run_kind="classification",
    )
