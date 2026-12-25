"""TorchTextClassifier on a tiny random-init DistilBERT built in the test (no hub access)."""

from __future__ import annotations

import re
import time
from pathlib import Path

import numpy as np
import pytest

pytest.importorskip("torch")
pytest.importorskip("transformers")

from ml.deep import text_encoder as te
from ml.deep.text_encoder import (
    TorchTextClassifier,
    classify_fit,
    maxrss_bytes,
    probe_step_seconds,
    write_tiny_checkpoint,
)

WORDS = ["aa", "bb", "cc", "x"]
BIG = 1e6  # the suite's own peak RSS must not trip the 6 GiB guard in these tests


@pytest.fixture(autouse=True)
def _offline(monkeypatch):
    monkeypatch.setenv("HF_HUB_OFFLINE", "1")


@pytest.fixture(scope="module")
def tiny(tmp_path_factory) -> str:
    return write_tiny_checkpoint(tmp_path_factory.mktemp("tiny"), WORDS, 3)


def toy(n_per_class: int = 30):
    X = ["aa x", "bb x", "cc x"] * n_per_class
    y = [0, 1, 2] * n_per_class
    return X, y


def make(tiny: str, **kw) -> TorchTextClassifier:
    args = {
        "model_source": tiny,
        "epochs": 15,
        "batch_size": 8,
        "lr": 2e-3,
        "patience": 99,
        "max_rss_gib": BIG,
        **kw,
    }
    return TorchTextClassifier(**args)


@pytest.fixture(scope="module")
def fitted(tiny):
    X, y = toy()
    return make(tiny).fit(X, y), X, y


def test_learns_a_toy_task(fitted):
    est, X, y = fitted
    proba = est.predict_proba(X)
    assert (est.predict(X) == np.array(y)).mean() > 0.9
    assert np.allclose(proba.sum(axis=1), 1.0, atol=1e-5)
    assert proba.shape == (len(X), 3)
    assert classify_fit(est) == ("ok", None)
    assert est.last_loss_ < est.first_loss_


def test_budget_stop_is_not_ok(tiny):
    X, y = toy()
    est = make(tiny, max_seconds=0.0).fit(X, y)
    assert est.stopped_by_budget_ is True and est.steps_ <= 1


def test_budget_before_first_validation_is_an_error(tiny):
    X, y = toy()
    est = make(tiny, max_seconds=0.0).fit(X, y)
    assert est.n_validations_ == 0
    assert classify_fit(est) == ("error", "budget before first validation")


def test_budget_after_validation_is_budget_stopped(tiny):
    X, y = toy(10)
    est = make(tiny, epochs=50)
    est.max_seconds = 1.0
    est.fit(X, y)  # fast enough to validate at least once before the second runs out
    status, _ = classify_fit(est)
    assert status in {"budget_stopped", "ok"}
    if est.stopped_by_budget_:
        assert status == "budget_stopped" and est.n_validations_ >= 1


def test_validation_rows_come_from_given_rows(tiny):
    X, y = toy(10)
    sentinel = "cc x aa"
    X = [*X, sentinel]
    y = [*y, 2]
    est = make(tiny, epochs=1).fit(X, y)
    pos = len(X) - 1
    assert pos in set(est.train_idx_) | set(est.val_idx_)
    assert set(est.train_idx_).isdisjoint(est.val_idx_)
    assert len(est.train_idx_) + len(est.val_idx_) == len(X)


def test_same_seed_is_deterministic_and_other_seed_differs(tiny):
    X, y = toy(10)
    a = make(tiny, epochs=2).fit(X, y).predict_proba(X)
    b = make(tiny, epochs=2).fit(X, y).predict_proba(X)
    c = make(tiny, epochs=2, random_state=7).fit(X, y).predict_proba(X)
    assert np.abs(a - b).max() < 1e-6
    assert np.abs(a - c).max() > 1e-6


def test_unknown_model_name_raises_offline_and_never_fetches():
    X, y = toy(5)
    with pytest.raises((OSError, ValueError)):
        TorchTextClassifier(model_source="no-such-org/no-such-model-xyz", max_rss_gib=BIG).fit(X, y)


def test_source_has_no_gpu_paths():
    src = Path(te.__file__).read_text()
    assert not re.search(r"\.to\(\s*[\"'](cuda|mps)", src)
    assert not re.search(r"\bmps\b", src, flags=re.I)
    assert 'torch.device("cpu")' in src


def test_rss_guard_is_an_error(tiny):
    X, y = toy(10)
    est = make(tiny, epochs=2, max_rss_gib=0.0).fit(X, y)
    assert classify_fit(est) == ("error", "rss over 0 GiB")


def test_maxrss_units_by_platform():
    assert maxrss_bytes(1000, "darwin") == 1000
    assert maxrss_bytes(1000, "linux") == 1000 * 1024


def test_probe_step_seconds_is_positive(tiny):
    X, y = toy(10)
    s = probe_step_seconds(X, y, n_steps=3, model_source=tiny, batch_size=8, max_rss_gib=BIG)
    assert 0.0 < s < 30.0


def test_clone_roundtrip(tiny):
    from sklearn.base import clone

    est = make(tiny)
    assert clone(est).get_params() == est.get_params()


def test_fit_does_not_sleep_past_budget(tiny):
    X, y = toy(10)
    t = time.monotonic()
    make(tiny, epochs=1000, max_seconds=0.5).fit(X, y)
    assert time.monotonic() - t < 10
