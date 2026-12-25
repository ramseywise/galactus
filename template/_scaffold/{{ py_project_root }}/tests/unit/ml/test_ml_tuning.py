"""The nested search: spaces are real, the search stays inside the training folds,
the fit count is measured, and the tuned row sits beside the untuned one without
taking its place.

Two instruments, because one cannot do both jobs. A boundary recorder wraps the
search and records which DataFrame index labels enter `fit` and `predict`; it runs
in the main process, so it is complete at any `n_jobs`. A fit counter sits at the
estimator and is read at `n_jobs=1` only.
"""

from __future__ import annotations

import warnings

import numpy as np
import pandas as pd
import pytest
from scipy.stats import loguniform
from sklearn.datasets import make_classification
from sklearn.linear_model import LogisticRegression
from sklearn.model_selection import ParameterSampler
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler

from ml.evaluation.splitting import make_splitter
from ml.selection import registry, tuning
from ml.selection.registry import get_search_space, get_spec
from ml.selection.tuning import TunedOutOfFold, TuningConfig, tuned_out_of_fold
from ml.workflows import classification
from ml.workflows.classification import run_classification

# ── helpers ──────────────────────────────────────────────────────────────────


class CountingLogistic(LogisticRegression):
    """A model-step classifier that counts its own fits (class level, serial runs)."""

    n_fit_calls = 0

    def fit(self, X, y, sample_weight=None):
        type(self).n_fit_calls += 1
        return super().fit(X, y, sample_weight=sample_weight)


def _frame(n: int = 200, *, groups: bool = False, weights=None, n_classes: int = 2, seed: int = 0):
    x_arr, y_arr = make_classification(
        n_samples=n,
        n_features=6,
        n_informative=4,
        n_classes=n_classes,
        weights=weights,
        random_state=seed,
    )
    rng = np.random.default_rng(seed)
    labels = rng.permutation(np.arange(1000, 1000 + n))  # shuffled, non-default index
    x = pd.DataFrame(x_arr, columns=[f"f{i}" for i in range(6)], index=labels)
    y = pd.Series(y_arr, index=labels, name="y")
    frame = x.copy()
    if groups:
        frame["g"] = np.repeat(np.arange(n // 4), 4)[:n]
    return x, y, frame


def _pipeline(model=None) -> Pipeline:
    return Pipeline(
        [("preprocess", StandardScaler()), ("model", model or LogisticRegression(max_iter=500))]
    )


SPACE = {"model__C": loguniform(1e-2, 1e1)}


class _Recorder:
    """Wraps a real search; records the index labels of every fit/predict call."""

    def __init__(self, search, log: list):
        self._search = search
        self._log = log

    def fit(self, X, y):
        self._log.append(("fit", tuple(X.index)))
        self._search.fit(X, y)
        return self

    def predict(self, X):
        self._log.append(("predict", tuple(X.index)))
        return self._search.predict(X)

    def predict_proba(self, X):
        self._log.append(("predict_proba", tuple(X.index)))
        return self._search.predict_proba(X)

    def __getattr__(self, item):
        return getattr(self._search, item)


def _install_recorder(monkeypatch, log: list, cvs: list | None = None):
    real = tuning.make_search

    def spy(pipeline, space, *, cfg, cv, seed):
        if cvs is not None:
            cvs.append(cv)
        return _Recorder(real(pipeline, space, cfg=cfg, cv=cv, seed=seed), log)

    monkeypatch.setattr(tuning, "make_search", spy)


def _assert_no_leak(log: list, outer_cv: list, x: pd.DataFrame) -> None:
    """Per outer fold, in call order: fit sees only that fold's training rows and
    none of its test rows; predict sees exactly that fold's test rows."""
    fits = [labels for kind, labels in log if kind == "fit"]
    preds = [labels for kind, labels in log if kind == "predict"]
    probas = [labels for kind, labels in log if kind == "predict_proba"]
    assert probas == preds, "predict_proba saw different rows from predict"
    assert len(fits) == len(outer_cv)
    assert len(preds) == len(outer_cv)
    for k, (train, test) in enumerate(outer_cv):
        tr, te = set(x.index[train]), set(x.index[test])
        assert set(fits[k]) <= tr, f"fold {k}: the search fitted on rows outside its training fold"
        assert not set(fits[k]) & te, f"fold {k}: an outer test row reached the search"
        assert set(preds[k]) == te, f"fold {k}: predict did not see exactly the test rows"


def _plan(frame, **kw):
    return make_splitter(n_splits=5, random_state=0, **kw)


# ── step 1: the registry's spaces ────────────────────────────────────────────


@pytest.mark.parametrize("name", ["logistic", "random_forest", "catboost"])
def test_search_spaces_are_valid_params(name):
    """Every sampled key is a real parameter: set it on the model and fit a few rows.

    `get_params()` is not enough for CatBoost, which lists only the parameters that
    were set, so a typo and a valid unset name look the same there.
    """
    if not get_spec(name).available:
        pytest.skip(f"{name} optional dependency not installed")
    space = get_search_space(name)
    x_arr, y_arr = make_classification(n_samples=80, n_features=5, random_state=0)
    for sampled in ParameterSampler(space, 5, random_state=0):
        assert all(key.startswith("model__") for key in sampled)
        params = {k.removeprefix("model__"): v for k, v in sampled.items()}
        for cheap in ("iterations", "n_estimators"):
            if cheap in params:
                params[cheap] = 5
        get_spec(name).build(**params).fit(x_arr, y_arr)


def test_spaces_default_none_for_untuned_models():
    assert get_search_space("lightgbm") is None
    assert get_search_space("kmeans") is None
    assert all(
        s.search_space is None
        for s in registry.REGISTRY.specs
        if s.name not in {"logistic", "random_forest", "catboost"}
    )


# ── step 2: the search module ────────────────────────────────────────────────


@pytest.mark.parametrize("n_jobs", [1, 2])
def test_no_outer_test_row_reaches_the_search(monkeypatch, n_jobs):
    x, y, frame = _frame()
    plan = _plan(frame, stratify=True)
    outer = list(plan.split(x, y, frame=frame))
    log: list = []
    _install_recorder(monkeypatch, log)
    cfg = TuningConfig(n_trials=3, n_jobs=n_jobs)
    out = tuned_out_of_fold(_pipeline(), SPACE, x, y, frame, outer, plan, cfg, 0)
    _assert_no_leak(log, outer, x)
    assert out.y_pred.shape == (len(x),)
    assert out.y_prob is not None and out.y_prob.shape == (len(x),)


def test_leaky_control_is_caught():
    """The same assertion, fed a search fitted on every row, must fail."""
    x, y, frame = _frame()
    plan = _plan(frame, stratify=True)
    outer = list(plan.split(x, y, frame=frame))
    log: list = []
    for _train, test in outer:
        log.append(("fit", tuple(x.index)))  # leaky: all rows, test rows included
        log.append(("predict", tuple(x.index[test])))
    with pytest.raises(AssertionError):
        _assert_no_leak(log, outer, x)


def test_inner_folds_stay_inside_the_outer_training_rows(monkeypatch):
    x, y, frame = _frame()
    plan = _plan(frame, stratify=True)
    outer = list(plan.split(x, y, frame=frame))
    cvs: list = []
    _install_recorder(monkeypatch, [], cvs)
    tuned_out_of_fold(_pipeline(), SPACE, x, y, frame, outer, plan, TuningConfig(n_trials=2), 0)
    assert len(cvs) == len(outer)
    for (train, _test), cv in zip(outer, cvs, strict=True):
        assert isinstance(cv, list)
        for fit_rows, val_rows in cv:
            assert max(fit_rows.max(), val_rows.max()) < len(train)
            assert not set(fit_rows) & set(val_rows)


def test_inner_folds_respect_groups(monkeypatch):
    x, y, frame = _frame(groups=True)
    plan = make_splitter(n_splits=5, group_col="g", random_state=0)
    outer = list(plan.split(x, y, frame=frame))
    cvs: list = []
    _install_recorder(monkeypatch, [], cvs)
    tuned_out_of_fold(_pipeline(), SPACE, x, y, frame, outer, plan, TuningConfig(n_trials=2), 0)
    for (train, _test), cv in zip(outer, cvs, strict=True):
        groups = frame["g"].iloc[train].to_numpy()
        for fit_rows, val_rows in cv:
            assert not set(groups[fit_rows]) & set(groups[val_rows])


def test_n_fits_is_counted_not_assumed():
    x, y, frame = _frame()
    plan = _plan(frame, stratify=True)
    outer = list(plan.split(x, y, frame=frame))
    cfg = TuningConfig(n_trials=4, inner_splits=3, n_jobs=1)

    CountingLogistic.n_fit_calls = 0
    pipe = _pipeline(CountingLogistic(max_iter=500))
    out = tuned_out_of_fold(pipe, SPACE, x, y, frame, outer, plan, cfg, 0)
    _, _, final_fits = tuning.tuned_full_fit(pipe, SPACE, x, y, frame, plan, cfg, 0)
    assert CountingLogistic.n_fit_calls == out.n_fits + final_fits
    assert out.n_fits + final_fits == (5 + 1) * (4 * 3 + 1)  # 78

    # two discrete candidates, four asked for: the count follows the two that ran
    CountingLogistic.n_fit_calls = 0
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        capped = tuned_out_of_fold(
            _pipeline(CountingLogistic(max_iter=500)),
            {"model__C": [0.1, 1.0]},
            x,
            y,
            frame,
            outer,
            plan,
            cfg,
            0,
        )
    assert CountingLogistic.n_fit_calls == capped.n_fits
    assert capped.n_fits == 5 * (2 * 3 + 1)  # 35: five outer folds, two real candidates


def test_rare_class_inner_fold_raises():
    x, y, frame = _frame(n=200, weights=[0.99, 0.01])
    y = pd.Series(np.zeros(len(y), dtype=int), index=y.index, name="y")
    y.iloc[[3, 150]] = 1  # two positives only
    plan = _plan(frame, stratify=True)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        outer = list(plan.split(x, y, frame=frame))
        with pytest.raises(ValueError, match="fewer than two classes"):
            tuned_out_of_fold(
                _pipeline(), SPACE, x, y, frame, outer, plan, TuningConfig(n_trials=2), 0
            )


def test_non_partitioning_outer_folds_raise():
    x, y, frame = _frame()
    plan = _plan(frame, stratify=True)
    outer = list(plan.split(x, y, frame=frame))[:3]  # three folds: some rows never tested
    with pytest.raises(ValueError, match="cover every row exactly once"):
        tuned_out_of_fold(_pipeline(), SPACE, x, y, frame, outer, plan, TuningConfig(n_trials=2), 0)


@pytest.mark.parametrize(
    ("kw", "message"),
    [({"n_trials": 0}, "n_trials"), ({"inner_splits": 1}, "inner_splits")],
)
def test_config_validates(kw, message):
    with pytest.raises(ValueError, match=message):
        TuningConfig(**kw)


# ── step 3: run_classification ───────────────────────────────────────────────


def _df(n: int = 300, **kw) -> pd.DataFrame:
    x, y, _ = _frame(n=n, **kw)
    df = x.reset_index(drop=True)
    df["target"] = y.to_numpy()
    return df


def _run(df, **kw):
    kw.setdefault("models", ["logistic", "random_forest"])
    return run_classification(
        df, target="target", calibrate=False, tune_trials=3, seed=7, tune=True, **kw
    )


def test_tuned_and_untuned_share_folds_and_seed(monkeypatch):
    df = _df()
    seen: list = []
    real = classification.tuned_out_of_fold

    def spy(**kw):
        seen.append(kw["outer_cv"])
        return real(**kw)

    monkeypatch.setattr(classification, "tuned_out_of_fold", spy)
    result = _run(df)

    x = df.drop(columns="target")
    expected = list(result.split_plan.split(x, df["target"], frame=df))
    assert len(seen) == 2  # logistic and random_forest
    for cv in seen:
        assert len(cv) == len(expected)
        for (a_tr, a_te), (b_tr, b_te) in zip(cv, expected, strict=True):
            assert np.array_equal(a_tr, b_tr) and np.array_equal(a_te, b_te)

    again = _run(df)
    first = {m.name: m.metrics.average_precision for m in result.models}
    second = {m.name: m.metrics.average_precision for m in again.models}
    assert first == second
    assert {"logistic", "logistic_tuned", "random_forest", "random_forest_tuned"} == set(first)


def test_tuned_row_does_not_displace_baseline(monkeypatch):
    df = _df()

    def perfect(**kw):
        y = kw["y"].to_numpy()
        return TunedOutOfFold(
            y_pred=y, y_prob=y.astype(float), fold_best_params=[{"model__C": 1.0}], n_fits=1
        )

    monkeypatch.setattr(classification, "tuned_out_of_fold", perfect)
    result = _run(df, models=["logistic"])
    assert result.models[0].name == "logistic_tuned"  # forced to rank first
    assert result.baseline is not None and result.baseline.name == "logistic"
    assert sum(m.is_baseline for m in result.models) == 1
    assert all(isinstance(m.estimator, Pipeline) for m in result.models)
    result.assert_no_transform_outside_pipeline()


def test_tune_off_adds_no_rows_and_no_search(monkeypatch):
    df = _df()

    def boom(**_kw):
        raise AssertionError("the search ran with tune=False")

    monkeypatch.setattr(classification, "tuned_out_of_fold", boom)
    result = run_classification(
        df, target="target", models=["logistic", "random_forest"], calibrate=False, seed=7
    )
    assert sorted(m.name for m in result.models) == ["logistic", "random_forest"]
    assert all(m.tuning is None for m in result.models)


def test_tune_off_ignores_invalid_tuning_arguments():
    """Untuned runs never use the tuning arguments, so they must not validate them."""
    df = _df()
    result = run_classification(
        df,
        target="target",
        models=["logistic"],
        calibrate=False,
        seed=7,
        tune=False,
        tune_trials=0,
        tune_inner_splits=1,
    )
    assert [m.name for m in result.models] == ["logistic"]


def test_failed_tuned_row_is_skipped_not_fatal(monkeypatch):
    """A search that raises costs only its `_tuned` row; the untuned row survives
    and the failure is recorded. Catches the except branch being removed or
    narrowed, which would abort the whole run."""
    df = _df()

    def boom(**_kw):
        raise RuntimeError("search exploded")

    monkeypatch.setattr(classification, "tuned_out_of_fold", boom)
    result = _run(df, models=["logistic"])
    names = [m.name for m in result.models]
    assert "logistic" in names
    assert "logistic_tuned" not in names
    assert result.skipped["logistic_tuned"] == "RuntimeError: search exploded"
    assert "logistic" not in result.skipped


@pytest.mark.parametrize(
    ("kw", "output", "expected"),
    [
        ({}, "binary", "average_precision"),
        ({"weights": [0.9, 0.1]}, "binary", "average_precision"),
        ({"n_classes": 3}, "multiclass", "roc_auc_ovr"),
    ],
)
def test_search_metric_is_the_ranking_headline(monkeypatch, kw, output, expected):
    df = _df(**kw)
    scorings: list = []
    real = classification.tuned_out_of_fold

    def spy(**k):
        scorings.append(k["cfg"].scoring)
        return real(**k)

    monkeypatch.setattr(classification, "tuned_out_of_fold", spy)
    _run(df, models=["logistic"], output=output)
    assert scorings == [expected]


def test_report_n_fits_matches_search(monkeypatch):
    df = _df()
    counts = {"n": 0}
    original = LogisticRegression.fit

    def counting(self, *a, **k):
        counts["n"] += 1
        return original(self, *a, **k)

    monkeypatch.setattr(LogisticRegression, "fit", counting)
    untuned = run_classification(
        df, target="target", models=["logistic"], calibrate=False, seed=7, n_splits=5
    )
    base_fits = counts["n"]
    counts["n"] = 0
    tuned = _run(df, models=["logistic"])
    tuned_fits = counts["n"] - base_fits  # the untuned row's own fits are in `base_fits`
    row = next(m for m in tuned.models if m.name == "logistic_tuned")
    assert row.tuning is not None
    assert row.tuning.n_fits == tuned_fits
    assert row.tuning.n_trials == 3
    assert untuned.models[0].tuning is None
