"""Did the MLP row learn anything? One out-of-fold pass over the run's own folds.

`cross_val_predict` inside `run_classification` discards each fold's model and keeps only
pooled scores, so a network that collapsed to a constant in one fold can hide in a pooled
number. This refits the MLP pipeline on the same folds, keeps each fold's held-out
probabilities and the first fold's training history, and hands them to
`credit_summary.learning_from_folds`, which decides.

Local compute only: no network, no spend.
"""

from __future__ import annotations

from ml.selection.registry import get_models
from ml.transform.encoders import build_transformer
from ml.workflows.base import build_pipeline
from sklearn.base import clone

from credit_summary import learning_from_folds


def mlp_learning_check(df, result, *, target: str, split_plan, seed: int) -> dict:
    """Fold-by-fold learning record for the `mlp` row of `result`."""
    features = list(result.column_plan.features)
    x, y = df[features], df[target]
    transformer = build_transformer(result.column_plan)
    estimator = get_models(
        family="classification", output="binary", include=["mlp"], random_state=seed
    )["mlp"]

    y_folds, prob_folds, diagnostic = [], [], None
    for train, test in split_plan.split(x, y, frame=df):
        pipeline = build_pipeline(clone(transformer), clone(estimator))
        pipeline.fit(x.iloc[train], y.iloc[train])
        prob_folds.append(pipeline.predict_proba(x.iloc[test])[:, -1])
        y_folds.append(y.iloc[test].to_numpy())
        if diagnostic is None:
            model = pipeline.named_steps["model"]
            losses = [h["val_loss"] for h in model.history_]
            diagnostic = {
                "fold": 1,
                "best_epoch": model.best_epoch_,
                "epochs_run": model.epochs_run_,
                "first_val_loss": round(losses[0], 4),
                "last_val_loss": round(losses[-1], 4),
            }
    return learning_from_folds(
        y_folds, prob_folds, diagnostic=diagnostic, max_epochs=estimator.max_epochs
    )
