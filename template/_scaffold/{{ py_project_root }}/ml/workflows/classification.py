"""Binary and multiclass classification, end to end.

One call takes a frame and a target name and returns a scored comparison across
every available model. The steps in between — infer column types, choose a
leakage-safe splitter, build a transformer, wrap everything in a Pipeline,
cross-validate, calibrate, pick a threshold — are the steps a person does by
hand every time and gets subtly wrong roughly one time in five.

The ordering is the load-bearing part:

1. Column types are inferred from the **training frame only** conceptually, but
   in practice from the whole frame's *dtypes and cardinality* — which is
   metadata, not signal. Nothing here is fitted outside the fold.
2. The splitter is chosen before anything is fitted, so no transform can precede
   the split.
3. Every transform lives inside the Pipeline, so `cross_val_predict` refits it
   per fold.

Out-of-fold predictions come from `cross_val_predict`, not from a single
train/test split. Every row gets a prediction from a model that never saw it,
which gives metrics computed over the whole frame instead of over one arbitrary
30% slice.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Sequence
from typing import Any

import pandas as pd
from sklearn.base import clone
from sklearn.model_selection import cross_val_predict

from ml.evaluation.band import choose_band
from ml.evaluation.calibration import assess_calibration, calibrate_classifier, recommend_method
from ml.evaluation.errors import MIN_SLICE_COUNT, error_slice_table, score_deciles
from ml.evaluation.metrics import classification_metrics, pr_curve, roc_curve_points
from ml.evaluation.splitting import RANDOM_STATE, SplitPlan, make_splitter, split_columns
from ml.evaluation.threshold import choose_threshold_out_of_fold, out_of_fold_flags
from ml.sampling.resample import build_sampler
from ml.selection.registry import get_models, get_search_space, get_spec
from ml.selection.tuning import TuningConfig, search_scoring, tuned_full_fit, tuned_out_of_fold
from ml.transform.columns import infer_column_types
from ml.transform.encoders import build_transformer
from ml.workflows.base import ModelResult, RunResult, TuningReport, _score, build_pipeline

logger = logging.getLogger(__name__)

IMBALANCE_THRESHOLD = 0.35
"""Minority-class fraction below which a run is treated as imbalanced — PR-AUC
leads the report and class weighting is worth applying."""


def run_classification(
    df: pd.DataFrame,
    *,
    target: str,
    output: str = "binary",
    models: list[str] | None = None,
    sampling: str = "class_weight",
    splitter: SplitPlan | None = None,
    group_col: str | None = None,
    time_col: str | None = None,
    n_splits: int = 5,
    calibrate: bool = True,
    cost_fp: float | None = None,
    cost_fn: float | None = None,
    seed: int = RANDOM_STATE,
    tune: bool = False,
    tune_trials: int = 20,
    tune_inner_splits: int = 3,
    tune_jobs: int = 1,
    slice_by: Sequence[str] | None = None,
    min_slice_count: int = MIN_SLICE_COUNT,
    review_cost: float | None = None,
    review_cost_basis: str = "stipulated",
) -> RunResult:
    """Fit and compare every available classifier on `df`.

    `models=None` runs everything registered for this family/output pair whose
    optional dependency is installed; the baseline is always included so the
    comparison has a floor. Models are returned ordered best-first by PR-AUC
    under imbalance, ROC-AUC otherwise.

    `cost_fp`/`cost_fn` are optional: supplying both adds a cost-optimal
    threshold to each binary result. Without them the models are scored but no
    operating point is recommended, which is the honest default — a threshold
    without a cost matrix is a guess wearing a number.

    `tune=True` adds, beside each model that has a search space, a `<name>_tuned`
    row: a seeded random search of `tune_trials` candidates run inside every outer
    training fold, scored on `tune_inner_splits` inner folds, over the same outer
    folds the untuned row used. It costs about `(K+1) x (T x I + 1)` fits per tuned
    model against `2K+1` for the untuned one, so it is off by default. The tuned
    row is never the baseline and is not calibrated.

    `slice_by` (column names of `df`) adds an error table by slice, plus score deciles,
    at an out-of-fold flag; `review_cost` adds an automate / review / reject band
    chosen out of fold. Both need `cost_fp` and `cost_fn`, are binary-only, and leave
    `ModelResult.error_slices` / `decision_band` as `None` when not asked for. A
    requested output that cannot be produced is listed in `RunResult.not_produced`.
    Only aggregates are kept on the result, never a per-row score.
    """
    if target not in df.columns:
        raise KeyError(f"target {target!r} is not a column in the frame: {list(df.columns)}")

    # The group and time columns are split metadata: they steer the folds and
    # must not reach the feature matrix. A group column is entity identity —
    # near-unique, so it would land in `high_cardinality` and be target-encoded,
    # which is the label leaking back in through the grouping contract.
    split_cols = [c for c in split_columns(splitter, group_col, time_col) if c in df.columns]
    plan = infer_column_types(df, target=target, exclude=split_cols)
    features = list(plan.features)
    if not features:
        raise ValueError(
            f"no usable feature columns were inferred from {len(df.columns)} columns. "
            "Every column was classified as unused — check dtypes and cardinality."
        )

    x = df[features]
    y = df[target]

    classes = sorted(y.dropna().unique().tolist())
    if len(classes) < 2:
        raise ValueError(
            f"target {target!r} has {len(classes)} distinct value(s); classification "
            "needs at least 2."
        )
    is_binary = len(classes) == 2
    if output == "binary" and not is_binary:
        raise ValueError(
            f"output='binary' was requested but target {target!r} has {len(classes)} "
            "classes. Pass output='multiclass'."
        )

    counts = y.value_counts()
    balance = {str(k): int(v) for k, v in counts.items()}
    minority_fraction = float(counts.min() / counts.sum())
    imbalanced = minority_fraction < IMBALANCE_THRESHOLD
    positive_label = classes[-1] if is_binary else None

    # Validated before any model is fitted: a bad argument fails the call, it does not
    # skip every model one by one at the per-model `except` below.
    if review_cost is not None and review_cost < 0:
        raise ValueError(f"review_cost must be non-negative, got {review_cost}")
    if min_slice_count < 1:
        raise ValueError(f"min_slice_count must be at least 1, got {min_slice_count}")
    if slice_by is not None and (
        isinstance(slice_by, str) or not all(isinstance(c, str) for c in slice_by)
    ):
        raise ValueError("slice_by must be a sequence of column names, not a single string")
    if not is_binary and (slice_by is not None or review_cost is not None):
        raise ValueError(
            "slice_by and review_cost are binary-classification outputs; "
            f"target {target!r} has {len(classes)} classes."
        )
    missing_costs = [n for n, v in (("cost_fp", cost_fp), ("cost_fn", cost_fn)) if v is None]
    if (slice_by is not None or review_cost is not None) and missing_costs:
        logger.warning(
            "slice_by/review_cost need an operating point and %s is missing: "
            "no error slices or decision band will be produced",
            " and ".join(missing_costs),
        )

    split_plan = splitter or make_splitter(
        n_splits=n_splits,
        group_col=group_col,
        time_col=time_col,
        # A temporal split cannot also be stratified; make_splitter raises on the
        # contradiction, so the flag has to follow the declared structure.
        stratify=time_col is None,
        random_state=seed,
    )

    transformer = build_transformer(plan)
    skipped: dict[str, str] = {}
    # `skipped` is an out-parameter: a model dropped for a missing or broken optional
    # dependency lands here with its reason, not silently absent from the table.
    specs = get_models(
        family="classification",
        output=output,
        include=models,
        random_state=seed,
        skipped=skipped,
    )

    results: list[ModelResult] = []

    # Built only when tuning: its __post_init__ validates, and an untuned run must
    # not fail on arguments it never uses.
    tuning_cfg = (
        TuningConfig(
            n_trials=tune_trials,
            inner_splits=tune_inner_splits,
            scoring=search_scoring(is_binary=is_binary),
            n_jobs=tune_jobs,
        )
        if tune
        else None
    )

    for name, estimator in specs.items():
        fit_kwargs: dict[str, Any] = {
            "name": name,
            "estimator": estimator,
            "transformer": transformer,
            "x": x,
            "y": y,
            "frame": df,
            "split_plan": split_plan,
            "sampling": sampling,
            "plan": plan,
            "classes": classes,
            "is_binary": is_binary,
            "imbalanced": imbalanced,
            "positive_label": positive_label,
            "calibrate": calibrate,
            "cost_fp": cost_fp,
            "cost_fn": cost_fn,
            "seed": seed,
            "slice_by": slice_by,
            "min_slice_count": min_slice_count,
            "review_cost": review_cost,
            "review_cost_basis": review_cost_basis,
        }
        try:
            result = _fit_one(**fit_kwargs)
        except Exception as exc:  # noqa: BLE001 - a failing model is skipped and recorded
            logger.warning("model %s failed and was skipped: %s", name, exc)
            skipped[name] = f"{type(exc).__name__}: {exc}"
            continue
        results.append(result)

        if tuning_cfg is not None and get_search_space(name) is not None:
            try:
                results.append(_fit_one(**fit_kwargs, tuning=tuning_cfg))  # f"{name}_tuned"
            except Exception as exc:  # noqa: BLE001 - a failing tuned model is skipped and recorded
                logger.warning("model %s_tuned failed and was skipped: %s", name, exc)
                skipped[f"{name}_tuned"] = f"{type(exc).__name__}: {exc}"

    results.sort(key=_score, reverse=True)

    not_produced = _not_produced(
        results, slice_by=slice_by, review_cost=review_cost, missing_costs=missing_costs
    )

    return RunResult(
        family="classification",
        output=output,
        target=target,
        models=results,
        column_plan=plan,
        split_plan=split_plan,
        n_rows=len(df),
        n_features=len(features),
        seed=seed,
        sampling=sampling,
        class_balance=balance,
        skipped=skipped,
        not_produced=not_produced,
    )


def _not_produced(results, *, slice_by, review_cost, missing_costs) -> list[dict[str, str]]:
    """Requested outputs a model did not get, each with the reason."""
    out: list[dict[str, str]] = []
    wanted = (
        ("error slices", slice_by is not None, lambda m: m.error_slices),
        ("decision band", review_cost is not None, lambda m: m.decision_band),
    )
    for what, requested, get in wanted:
        if not requested:
            continue
        for model in results:
            if get(model) is not None:
                continue
            if missing_costs:
                reason = f"{' and '.join(missing_costs)} not given: no operating point"
            else:
                reason = "the model produced no probabilities"
            out.append({"what": f"{what} for {model.name}", "reason": reason})
    return out


def _fit_one(
    *,
    name: str,
    estimator: Any,
    transformer: Any,
    x: pd.DataFrame,
    y: pd.Series,
    frame: pd.DataFrame,
    split_plan: SplitPlan,
    sampling: str,
    plan: Any,
    classes: list[Any],
    is_binary: bool,
    imbalanced: bool,
    positive_label: Any,
    calibrate: bool,
    cost_fp: float | None,
    cost_fn: float | None,
    seed: int,
    tuning: TuningConfig | None = None,
    slice_by: Sequence[str] | None = None,
    min_slice_count: int = MIN_SLICE_COUNT,
    review_cost: float | None = None,
    review_cost_basis: str = "stipulated",
) -> ModelResult:
    """Cross-validate one model and assemble its `ModelResult`.

    With `tuning`, the out-of-fold predictions come from a search run inside each
    outer training fold (see `ml.selection.tuning`), the row is named
    `<name>_tuned`, is never the baseline, and is not calibrated.
    """
    spec = get_spec(name)
    started = time.perf_counter()
    space = get_search_space(name) if tuning is not None else None
    if tuning is not None and space is None:
        raise ValueError(f"model {name!r} has no search space to tune")

    sampler = _make_sampler(sampling, plan=plan, x=x, seed=seed)
    # clone() so the registry's instance is never fitted — a shared fitted
    # estimator across calls would make the second run's "fresh" model stale.
    pipeline = build_pipeline(clone(transformer), clone(estimator), sampler=sampler)

    # `frame=` so the splitter reads its group/time columns from the source frame;
    # `x` no longer carries them. The yielded indices are positional and the two
    # frames share row order, so they stay valid against `x`.
    cv = list(split_plan.split(x, y, frame=frame))
    tuned_oof = None
    if tuning is not None:
        logger.info("tuning %s: %d trials, scoring=%s", name, tuning.n_trials, tuning.scoring)
        tuned_oof = tuned_out_of_fold(
            pipeline=pipeline,
            space=space,
            x=x,
            y=y,
            frame=frame,
            outer_cv=cv,
            split_plan=split_plan,
            cfg=tuning,
            seed=seed,
            proba=hasattr(estimator, "predict_proba"),
            binary=is_binary,
        )
        y_pred, y_prob = tuned_oof.y_pred, tuned_oof.y_prob
    else:
        y_pred = cross_val_predict(pipeline, x, y, cv=cv, method="predict")

        y_prob = None
        if hasattr(estimator, "predict_proba"):
            probabilities = cross_val_predict(pipeline, x, y, cv=cv, method="predict_proba")
            y_prob = probabilities[:, -1] if is_binary else probabilities

    metrics = classification_metrics(
        y,
        y_pred,
        y_prob,
        labels=classes,
        positive_label=positive_label if is_binary else 1,
    )

    curves: dict[str, Any] = {}
    calibration = None
    threshold = None
    error_slices = None
    decision_band = None

    if is_binary and y_prob is not None:
        curves["pr"] = pr_curve(y, y_prob, positive_label=positive_label)
        curves["roc"] = roc_curve_points(y, y_prob, positive_label=positive_label)

        if calibrate and tuning is None:
            calibration = _calibrate(
                pipeline=pipeline,
                x=x,
                y=y,
                cv=cv,
                raw_prob=y_prob,
                positive_label=positive_label,
            )

        if cost_fp is not None and cost_fn is not None:
            # `y_prob` is out-of-fold, and the threshold selection is too: each
            # fold's operating point is chosen on the other folds' rows and
            # scored on its own, so precision/recall/expected_cost describe
            # rows the sweep never saw. The returned threshold itself is the
            # deployable full-data choice; `fold_thresholds` shows its
            # stability across folds.
            threshold = choose_threshold_out_of_fold(
                y,
                y_prob,
                cv,
                cost_fp=cost_fp,
                cost_fn=cost_fn,
                positive_label=positive_label,
            )
            # Positional rows throughout: `cv`, `y_prob` and `frame` share row order and
            # the frame's index is never used to align. Only finished tables are kept.
            if slice_by is not None:
                flags, _ = out_of_fold_flags(
                    y,
                    y_prob,
                    cv,
                    cost_fp=cost_fp,
                    cost_fn=cost_fn,
                    positive_label=positive_label,
                )
                error_slices = error_slice_table(
                    y,
                    flags,
                    frame,
                    list(slice_by),
                    deciles=score_deciles(y_prob),
                    cost_fp=cost_fp,
                    cost_fn=cost_fn,
                    positive_label=positive_label,
                    min_count=min_slice_count,
                )
            if review_cost is not None:
                decision_band = choose_band(
                    y,
                    y_prob,
                    cv,
                    cost_fp=cost_fp,
                    cost_fn=cost_fn,
                    review_cost=review_cost,
                    positive_label=positive_label,
                    cost_basis=review_cost_basis,
                )

    # Fit on the full frame last: the metrics above are out-of-fold, and the
    # returned estimator is the one to persist and serve.
    report = None
    if tuning is not None and tuned_oof is not None:
        pipeline, final_params, final_fits = tuned_full_fit(
            pipeline, space, x, y, frame, split_plan, tuning, seed
        )
        report = TuningReport(
            n_trials=tuning.n_trials,
            inner_splits=tuning.inner_splits,
            scoring=tuning.scoring,
            fold_best_params=tuned_oof.fold_best_params,
            final_params=final_params,
            n_fits=tuned_oof.n_fits + final_fits,
        )
        logger.info(
            "tuned %s: %d fits in %.1fs",
            name,
            report.n_fits,
            time.perf_counter() - started,
        )
    else:
        pipeline.fit(x, y)

    return ModelResult(
        name=f"{name}_tuned" if tuning is not None else name,
        estimator=pipeline,
        metrics=metrics,
        is_baseline=spec.is_baseline and tuning is None,
        curves=curves,
        calibration=calibration,
        threshold=threshold,
        error_slices=error_slices,
        decision_band=decision_band,
        fit_seconds=time.perf_counter() - started,
        notes=spec.notes,
        tuning=report,
    )


def _make_sampler(sampling: str, *, plan: Any, x: pd.DataFrame, seed: int) -> Any:
    """Build the fold-level sampler, or `None` for the weight-only strategies.

    `class_weight` and `none` need no pipeline step — the first is handled by the
    estimator's own weighting and the second is a no-op — so returning `None`
    keeps the pipeline one step shorter rather than inserting a passthrough.
    """
    if sampling in ("none", "class_weight"):
        return None

    categorical = set(plan.categorical) | set(plan.high_cardinality)
    indices = [i for i, col in enumerate(x.columns) if col in categorical]
    return build_sampler(
        sampling,
        categorical_indices=indices or None,
        random_state=seed,
    )


def _calibrate(*, pipeline: Any, x: pd.DataFrame, y: pd.Series, cv: list, raw_prob, positive_label):
    """Cross-validate a calibrated copy and report the before/after."""
    method = recommend_method(len(y))
    try:
        calibrated = calibrate_classifier(clone(pipeline), method=method, cv=3)
        adjusted = cross_val_predict(calibrated, x, y, cv=cv, method="predict_proba")[:, -1]
    except Exception as exc:  # noqa: BLE001 - calibration is optional; logged, uncalibrated probabilities reported
        logger.warning("calibration failed, reporting uncalibrated probabilities: %s", exc)
        return None

    return assess_calibration(y, raw_prob, adjusted, method=method, positive_label=positive_label)
