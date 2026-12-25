"""Hyperparameter search inside the out-of-fold loop, under a stated trial budget.

The search is a seeded `RandomizedSearchCV` fitted on each *outer training fold
only*. Its validation folds are carved out of those same training rows, so an
outer test row never reaches a candidate's score, the choice of parameters, or the
refit. The outer test rows are touched once, by `predict`, after the search has
finished. That is what makes the tuned score as out-of-fold as the untuned one.

Cost is stated, not hidden: a tuned model costs `(K + 1) x (T x I + 1)` fits
(K outer folds, T trials, I inner folds). `n_fits` is summed from each search's own
`cv_results_`, never typed in, because the discrete spaces cap `T` and a rare class
can shrink `I`.

Pure scikit-learn plus scipy distributions; no further dependency.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pandas as pd
from sklearn.base import clone
from sklearn.model_selection import RandomizedSearchCV

from ml.evaluation.splitting import SplitPlan, make_splitter


@dataclass(frozen=True)
class TuningConfig:
    """How big the search is. Defaults are the stated budget: 20 trials, 3 inner folds."""

    n_trials: int = 20
    inner_splits: int = 3
    scoring: str = "average_precision"
    n_jobs: int = 1

    def __post_init__(self) -> None:
        if self.n_trials < 1:
            raise ValueError(f"n_trials must be at least 1, got {self.n_trials}")
        if self.inner_splits < 2:
            raise ValueError(f"inner_splits must be at least 2, got {self.inner_splits}")


@dataclass
class TunedOutOfFold:
    """Out-of-fold predictions from a nested search, plus what it cost."""

    y_pred: np.ndarray
    y_prob: np.ndarray | None
    fold_best_params: list[dict[str, Any]] = field(default_factory=list)
    n_fits: int = 0


def search_scoring(*, is_binary: bool) -> str:
    """The metric the search maximises: the one the comparison table ranks by.

    `_score` ranks classifiers by `headline(imbalanced=True)`: average precision
    for a binary run with probabilities, ROC-AUC otherwise.
    """
    return "average_precision" if is_binary else "roc_auc_ovr"


def make_search(
    pipeline: Any, space: dict[str, Any], *, cfg: TuningConfig, cv: list, seed: int
) -> RandomizedSearchCV:
    """A seeded search over `space`, scored on the explicit `cv` pairs."""
    return RandomizedSearchCV(
        pipeline,
        space,
        n_iter=cfg.n_trials,
        scoring=cfg.scoring,
        cv=cv,
        refit=True,
        random_state=seed,
        n_jobs=cfg.n_jobs,
        error_score="raise",
    )


def _inner_folds(
    x: pd.DataFrame,
    y: pd.Series,
    frame: pd.DataFrame,
    train: np.ndarray,
    outer_plan: SplitPlan,
    cfg: TuningConfig,
    seed: int,
    *,
    label: str,
) -> list[tuple[np.ndarray, np.ndarray]]:
    """Validation folds made from `train` rows alone, positional within `train`.

    The outer plan's group and time columns are reused so a grouped run is searched
    with grouped inner folds: otherwise one entity sits on both sides of an inner
    fold and the search would pick on an optimistic score.
    """
    inner_plan = make_splitter(
        n_splits=cfg.inner_splits,
        group_col=outer_plan.group_col,
        time_col=outer_plan.time_col,
        stratify=outer_plan.time_col is None,
        random_state=seed,
    )
    x_tr, y_tr, frame_tr = x.iloc[train], y.iloc[train], frame.iloc[train]
    folds = list(inner_plan.split(x_tr, y_tr, frame=frame_tr))
    for i, (fit_rows, val_rows) in enumerate(folds):
        if y_tr.iloc[fit_rows].nunique() < 2 or y_tr.iloc[val_rows].nunique() < 2:
            raise ValueError(
                f"{label}: inner fold {i} holds fewer than two classes, so a candidate's "
                "score is undefined there and the search would choose arbitrarily. "
                "The rarest class is too small to tune on."
            )
    return folds


def _plain(params: dict[str, Any]) -> dict[str, Any]:
    """Native Python values, so the params serialise to JSON."""
    return {k: (v.item() if isinstance(v, np.generic) else v) for k, v in params.items()}


def _search_fits(search: Any, n_inner: int) -> int:
    """Fits one search ran: each candidate on each inner fold, plus the refit."""
    return len(search.cv_results_["params"]) * n_inner + 1


def tuned_out_of_fold(
    pipeline: Any,
    space: dict[str, Any],
    x: pd.DataFrame,
    y: pd.Series,
    frame: pd.DataFrame,
    outer_cv: list[tuple[np.ndarray, np.ndarray]],
    split_plan: SplitPlan,
    cfg: TuningConfig,
    seed: int,
    *,
    proba: bool = True,
    binary: bool = True,
) -> TunedOutOfFold:
    """Out-of-fold predictions where each outer fold chose its own parameters.

    `outer_cv` is the list the untuned row already used, so both rows see the same
    folds. The outer test folds must cover every row exactly once.
    """
    covered = np.sort(np.concatenate([np.asarray(test) for _, test in outer_cv]))
    if not np.array_equal(covered, np.arange(len(x))):
        raise ValueError(
            "the outer test folds do not cover every row exactly once (a temporal split "
            "leaves its earliest rows untested); tuned predictions would have gaps."
        )

    tests: list[np.ndarray] = []
    preds: list[np.ndarray] = []
    probs: list[np.ndarray] = []
    best: list[dict[str, Any]] = []
    n_fits = 0

    for k, (train, test) in enumerate(outer_cv):
        inner = _inner_folds(x, y, frame, train, split_plan, cfg, seed, label=f"outer fold {k}")
        search = make_search(clone(pipeline), space, cfg=cfg, cv=inner, seed=seed)
        search.fit(x.iloc[train], y.iloc[train])  # outer-test rows never reach here
        x_test = x.iloc[test]
        preds.append(np.asarray(search.predict(x_test)))
        if proba:
            p = np.asarray(search.predict_proba(x_test))
            probs.append(p[:, -1] if binary else p)
        tests.append(np.asarray(test))
        best.append(_plain(search.best_params_))
        n_fits += _search_fits(search, len(inner))

    order = np.argsort(np.concatenate(tests), kind="stable")
    return TunedOutOfFold(
        y_pred=np.concatenate(preds)[order],
        y_prob=np.concatenate(probs)[order] if proba else None,
        fold_best_params=best,
        n_fits=n_fits,
    )


def tuned_full_fit(
    pipeline: Any,
    space: dict[str, Any],
    x: pd.DataFrame,
    y: pd.Series,
    frame: pd.DataFrame,
    split_plan: SplitPlan,
    cfg: TuningConfig,
    seed: int,
) -> tuple[Any, dict[str, Any], int]:
    """One search on all rows: the deployable `best_estimator_` (a Pipeline), its
    parameters, and the fits it took. The score that goes with it is the
    out-of-fold one, not this search's own."""
    inner = _inner_folds(
        x, y, frame, np.arange(len(x)), split_plan, cfg, seed, label="final search"
    )
    search = make_search(clone(pipeline), space, cfg=cfg, cv=inner, seed=seed)
    search.fit(x, y)
    return search.best_estimator_, _plain(search.best_params_), _search_fits(search, len(inner))
