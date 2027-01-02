"""HOG features and the small convolutional document classifier (contract tests, no score claims)."""

from __future__ import annotations

import numpy as np

from ml.deep import synthetic_docs as sd
from ml.deep.vision_cnn import hog_features


def test_hog_shape_and_offset_invariance():
    X, _, _ = sd.make_documents(6, seed=1)
    f = hog_features(X)
    assert f.shape == (6, 7 * 7 * 4 * 8)
    shifted = np.clip(X.astype(int) // 2 + 20, 0, 255).astype(np.uint8)
    pure = X.astype(float) + 0.0
    assert np.allclose(hog_features(pure), hog_features(pure + 30.0), atol=1e-6)
    assert np.isfinite(f).all() and np.isfinite(hog_features(shifted)).all()


def test_hog_is_finite_on_blank_image():
    blank = np.full((2, 64, 64), 255, dtype=np.uint8)
    f = hog_features(blank)
    assert np.isfinite(f).all() and np.allclose(f, 0.0)


# ── ConvDocClassifier contract ───────────────────────────────────────────────

import json  # noqa: E402
import subprocess  # noqa: E402
import sys  # noqa: E402
from pathlib import Path  # noqa: E402

import pytest  # noqa: E402
import torch  # noqa: E402
from sklearn.base import clone  # noqa: E402

from ml.deep.vision_cnn import (  # noqa: E402
    ConvDocClassifier,
    classify_vision_fit,
    majority_floor,
)
from ml.text.compare import macro_f1  # noqa: E402

# The directory that holds ml/, found from the imported package: a rendered project puts
# ml/ under its source root and the tests beside it, so counting up from this file misses.
SCAFFOLD_ROOT = Path(sd.__file__).resolve().parents[2]


def _small(n=96, seed=0):
    X, y, _ = sd.make_documents(n, seed)
    return X, y


def test_conv_classifier_beats_constant_floor():
    tr, _, te = sd.split_seeds(0)
    X, y, _ = sd.make_documents(240, tr)
    Xt, yt, _ = sd.make_documents(160, te)
    est = ConvDocClassifier(epochs=3, random_state=0).fit(X, y)
    pred = est.predict(Xt)
    assert len(set(pred.tolist())) > 1  # not a constant predictor
    assert macro_f1(yt, pred, 4) > majority_floor(yt, 4)


def test_same_seed_rerun_gives_identical_probabilities():
    X, y = _small()
    a = ConvDocClassifier(epochs=2, random_state=3).fit(X, y).predict_proba(X)
    b = ConvDocClassifier(epochs=2, random_state=3).fit(X, y).predict_proba(X)
    assert np.array_equal(a, b)


def test_normalisation_statistics_use_train_idx_only():
    X, y = _small(120)
    a = ConvDocClassifier(epochs=1, random_state=1).fit(X, y)
    X2 = X.copy()
    X2[a.val_idx_] = 255 - X2[a.val_idx_]  # mutate validation rows only
    b = ConvDocClassifier(epochs=1, random_state=1).fit(X2, y)
    assert np.array_equal(a.train_idx_, b.train_idx_)
    assert np.array_equal(a.mean_, b.mean_) and np.array_equal(a.std_, b.std_)
    assert set(a.train_idx_).isdisjoint(a.val_idx_)


def test_tiny_budget_sets_stopped_by_budget():
    X, y = _small()
    est = ConvDocClassifier(epochs=3, max_seconds=0.0).fit(X, y)
    assert est.stopped_by_budget_ is True
    assert classify_vision_fit(est)[0] == "error"  # budget before the first validation


def test_classify_vision_fit_ok_and_budget_stopped():
    X, y = _small()
    ok = ConvDocClassifier(epochs=1).fit(X, y)
    assert classify_vision_fit(ok) == ("ok", None)
    ok.stopped_by_budget_ = True
    assert classify_vision_fit(ok)[0] == "budget_stopped"
    ok.error_reason_ = "boom"
    assert classify_vision_fit(ok) == ("error", "boom")


def test_attribute_contract_and_clone():
    X, y = _small()
    est = ConvDocClassifier(epochs=1, random_state=5)
    c = clone(est)
    assert c.get_params() == est.get_params()
    est.fit(X, y)
    for name in (
        "classes_",
        "train_idx_",
        "val_idx_",
        "history_",
        "steps_",
        "stopped_by_budget_",
        "error_reason_",
        "fit_seconds_",
        "model_",
    ):
        assert hasattr(est, name), name
    assert est.max_seconds > 0 and est.random_state == 5


def test_fit_restores_thread_count():
    X, y = _small(48)
    before = torch.get_num_threads()
    ConvDocClassifier(epochs=1).fit(X, y)
    assert torch.get_num_threads() == before


def test_augmentation_only_sees_train_rows(monkeypatch):
    X, y = _small(120)
    seen: list[np.ndarray] = []
    real = sd.augment_batch

    def spy(batch, rng, **kw):
        seen.append(np.array(batch, copy=True))
        return real(batch, rng, **kw)

    monkeypatch.setattr(sd, "augment_batch", spy)
    est = ConvDocClassifier(epochs=1, random_state=2).fit(X, y)
    assert seen
    train_rows = {r.tobytes() for r in X[est.train_idx_]}
    val_rows = {r.tobytes() for r in X[est.val_idx_]}
    for batch in seen:
        for row in batch:
            assert row.tobytes() in train_rows
            assert row.tobytes() not in val_rows


_SUBPROCESS_SCRIPT = """
import json, hashlib
from ml.deep import synthetic_docs as sd
from ml.deep.vision_cnn import ConvDocClassifier
X, y, _ = sd.make_documents(96, 0)
est = ConvDocClassifier(epochs=2, random_state=4).fit(X, y)
pred = est.predict(X)
print(json.dumps({"steps": est.steps_, "epochs": len(est.history_),
                  "pred": hashlib.sha1(pred.tobytes()).hexdigest()}))
"""


def test_fresh_interpreters_agree_on_stop_epoch_and_predictions():
    outs = []
    for _ in range(2):
        r = subprocess.run(
            [sys.executable, "-c", _SUBPROCESS_SCRIPT],
            capture_output=True,
            text=True,
            check=True,
            cwd=SCAFFOLD_ROOT,
            env={"PYTHONPATH": str(SCAFFOLD_ROOT), "PATH": "/usr/bin:/bin"},
        )
        outs.append(json.loads(r.stdout.strip().splitlines()[-1]))
    assert outs[0] == outs[1]


def test_majority_floor_is_computed_not_hardcoded():
    y = np.array([0, 1, 2, 3] * 10)
    assert majority_floor(y, 4) == pytest.approx(macro_f1(y, np.zeros_like(y), 4))
    assert majority_floor(y, 4) < 0.2
