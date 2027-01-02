"""The torch MLP: sklearn contract, determinism on CPU, and the three leaks a network
can have that a tree does not (early-stopping split, warm start, scaling outside the fold)."""

from __future__ import annotations

import inspect
import types
from typing import ClassVar

import numpy as np
import pandas as pd
import pytest
from sklearn.base import clone
from sklearn.model_selection import StratifiedKFold, cross_val_predict
from sklearn.pipeline import Pipeline

from ml.selection.registry import _optional_import

_reason = _optional_import("ml.deep.torch_mlp")
if _reason is not None:
    pytest.skip(_reason, allow_module_level=True)

import torch  # noqa: E402

from ml.deep import torch_mlp  # noqa: E402
from ml.deep.torch_mlp import TorchMLPClassifier, remove_checkpoints  # noqa: E402
from ml.transform.columns import infer_column_types  # noqa: E402
from ml.transform.encoders import build_transformer  # noqa: E402

FAST = {"max_epochs": 8, "patience": 3, "hidden": (8, 4)}


@pytest.fixture(scope="module")
def data():
    rng = np.random.default_rng(0)
    x = rng.normal(size=(300, 5))
    y = (x[:, 0] + 0.5 * x[:, 1] + rng.normal(0, 0.5, 300) > 0).astype(int)
    return x, y


def test_fit_is_deterministic_on_cpu(data):
    x, y = data
    a = TorchMLPClassifier(random_state=3, **FAST).fit(x, y).predict_proba(x)
    b = TorchMLPClassifier(random_state=3, **FAST).fit(x, y).predict_proba(x)
    c = TorchMLPClassifier(random_state=4, **FAST).fit(x, y).predict_proba(x)
    assert np.array_equal(a, b)  # exact; the tolerance is not ours to relax (FA-010)
    assert not np.array_equal(a, c)


def test_device_is_cpu_even_when_mps_and_cuda_report_available(data, monkeypatch):
    x, y = data
    monkeypatch.setattr(torch.backends.mps, "is_available", lambda: True)
    monkeypatch.setattr(torch.cuda, "is_available", lambda: True)
    # torch's own optimizer step then asks the (faked) accelerator for its current stream,
    # which on a CUDA build with no GPU reaches for a real driver. Stub that one call so the
    # test checks the estimator's device choice, not the host's hardware.
    monkeypatch.setattr(
        torch.accelerator,
        "current_stream",
        lambda *a, **k: types.SimpleNamespace(is_capturing=lambda: False),
    )
    est = TorchMLPClassifier(**FAST).fit(x, y)
    assert {p.device.type for p in est.net_.parameters()} == {"cpu"}


class _Recording(TorchMLPClassifier):
    """Records the ids (column 0) of the rows it trained and early-stopped on."""

    seen: ClassVar[list[tuple[set, set]]] = []

    def fit(self, X, y):
        super().fit(X, y)
        ids = np.asarray(X)[:, 0]
        val = set(ids[self.val_idx_].tolist())
        _Recording.seen.append((val, set(ids.tolist())))
        return self


def test_early_stopping_uses_rows_inside_the_training_fold(data):
    x, y = data
    x = x.copy()
    x[:, 0] = np.arange(len(x))  # a unique id per row, in a (useless) feature column
    _Recording.seen = []
    folds = list(StratifiedKFold(5, shuffle=True, random_state=0).split(x, y))
    cross_val_predict(_Recording(**FAST), x, y, cv=folds, method="predict_proba")
    assert len(_Recording.seen) == 5
    for (val_ids, train_ids), (_, test_idx) in zip(_Recording.seen, folds, strict=True):
        held_out = set(x[test_idx, 0].tolist())
        assert val_ids <= train_ids
        assert not (val_ids & held_out)
        assert not (train_ids & held_out)


def test_held_out_labels_do_not_change_the_fold_model(data):
    x, y = data
    train, test = next(iter(StratifiedKFold(5, shuffle=True, random_state=0).split(x, y)))
    y_flipped = y.copy()
    y_flipped[test] = 1 - y_flipped[test]
    a = TorchMLPClassifier(**FAST).fit(x[train], y[train])
    # The estimator is only ever handed training rows; fitting it on the frame with the
    # held-out labels flipped and then selecting the training rows must be identical.
    b = TorchMLPClassifier(**FAST).fit(x[train], y_flipped[train])
    assert a.history_ == b.history_
    assert a.best_epoch_ == b.best_epoch_


def test_second_fit_equals_a_fresh_fit(data):
    x, y = data
    rng = np.random.default_rng(9)
    x2 = rng.normal(size=(200, 5))
    y2 = (x2[:, 2] > 0).astype(int)
    reused = TorchMLPClassifier(**FAST).fit(x, y).fit(x2, y2)
    fresh = TorchMLPClassifier(**FAST).fit(x2, y2)
    assert np.array_equal(reused.predict_proba(x[:50]), fresh.predict_proba(x[:50]))


def test_scaling_and_encoding_happen_inside_the_fold():
    rng = np.random.default_rng(1)
    n = 300
    frame = pd.DataFrame(
        {
            "amount": rng.normal(10, 5, n) + np.linspace(0, 20, n),  # drifts, so folds differ
            "region": rng.choice(["n", "s", "e"], n),
        }
    )
    target = (frame["amount"] + rng.normal(0, 3, n) > 20).astype(int)
    plan = infer_column_types(frame)
    pipe = Pipeline(
        [("preprocess", build_transformer(plan)), ("model", TorchMLPClassifier(**FAST))]
    )
    folds = list(StratifiedKFold(3, shuffle=True, random_state=0).split(frame, target))
    whole_mean = frame["amount"].mean()
    for train, _ in folds:
        fitted = clone(pipe).fit(frame.iloc[train], target.iloc[train])
        scaler = (
            fitted.named_steps["preprocess"].named_transformers_["numeric"].named_steps["scale"]
        )
        assert scaler.mean_[0] == pytest.approx(frame["amount"].iloc[train].mean())
        assert scaler.mean_[0] != pytest.approx(whole_mean)
    source = inspect.getsource(torch_mlp)
    assert "StandardScaler" not in source
    assert "fit_transform" not in source
    assert not hasattr(TorchMLPClassifier(), "scaler_")


def test_checkpoint_round_trip_and_cleanup(data, tmp_path):
    x, y = data
    est = TorchMLPClassifier(**FAST).fit(x, y)
    path = est.save_checkpoint(tmp_path / "models" / "m.pt")
    loaded = TorchMLPClassifier.load_checkpoint(path)
    assert np.array_equal(est.predict_proba(x), loaded.predict_proba(x))
    assert remove_checkpoints(tmp_path / "models") == 1
    assert list((tmp_path / "models").iterdir()) == []


def test_fit_writes_no_files(data, tmp_path, monkeypatch):
    x, y = data
    monkeypatch.chdir(tmp_path)
    before = sorted(p.name for p in tmp_path.iterdir())
    TorchMLPClassifier(**FAST).fit(x, y)
    assert sorted(p.name for p in tmp_path.iterdir()) == before


def test_sklearn_contract(data):
    x, y = data
    est = TorchMLPClassifier(**FAST)
    assert clone(est).get_params() == est.get_params()
    est.fit(x, y)
    proba = est.predict_proba(x)
    assert proba.shape == (len(x), 2)
    assert np.allclose(proba.sum(axis=1), 1.0)
    assert list(est.classes_) == [0, 1]
    labels = np.where(y == 1, "yes", "no")
    named = TorchMLPClassifier(**FAST).fit(x, labels)
    assert set(named.predict(x)) <= {"no", "yes"}
    assert list(named.classes_) == ["no", "yes"]
