"""Dynamic int8 copy of the encoder, and the latency table."""

from __future__ import annotations

import time

import numpy as np
import pytest

pytest.importorskip("torch")
pytest.importorskip("transformers")

import torch
from torch import nn

from ml.deep import text_encoder as te
from ml.deep.text_encoder import (
    TorchTextClassifier,
    count_modules,
    latency_table,
    quantize_dynamic_int8,
    state_dict_bytes,
    write_tiny_checkpoint,
)
from ml.text.compare import Deadline

pytestmark = pytest.mark.filterwarnings("ignore::UserWarning")


@pytest.fixture(scope="module")
def fitted(tmp_path_factory):
    import os

    os.environ["HF_HUB_OFFLINE"] = "1"
    path = write_tiny_checkpoint(tmp_path_factory.mktemp("tinyq"), ["aa", "bb", "cc", "x"], 3)
    X = ["aa x", "bb x", "cc x"] * 30
    y = [0, 1, 2] * 30
    est = TorchTextClassifier(
        model_source=path, epochs=15, batch_size=8, lr=2e-3, patience=99, max_rss_gib=1e6
    ).fit(X, y)
    return est, X


def test_linear_layers_are_replaced(fitted):
    est, _ = fitted
    q = quantize_dynamic_int8(est)
    assert q.status == "ok"
    n_float = count_modules(est.model_, nn.Linear)
    n_int8 = count_modules(q.model_, torch.ao.nn.quantized.dynamic.Linear)
    assert n_int8 == n_float > 0


def test_int8_probabilities_and_agreement(fitted):
    est, X = fitted
    q = quantize_dynamic_int8(est)
    texts = (X * 2)[:50]
    p = q.predict_proba(texts)
    assert np.isfinite(p).all() and np.allclose(p.sum(axis=1), 1.0, atol=1e-4)
    assert (q.predict(texts) == est.predict(texts)).mean() >= 0.9  # amendment X8


def test_int8_state_is_smaller(fitted):
    est, _ = fitted
    q = quantize_dynamic_int8(est)
    assert state_dict_bytes(q.model_) < state_dict_bytes(est.model_)


def test_failed_quantisation_is_an_error_row_without_numbers(fitted, monkeypatch):
    est, X = fitted

    def boom(*a, **k):
        raise RuntimeError("unsupported on this build")

    monkeypatch.setattr(torch.ao.quantization, "quantize_dynamic", boom)
    q = quantize_dynamic_int8(est)
    assert q.status == "error" and q.reason
    table = latency_table({"float": est, "int8": q}, X, n=5, warmup=1)
    assert table["int8"]["status"] == "error" and "median_ms" not in table["int8"]
    assert table["float"]["status"] == "ok"


def test_latency_table_measures_a_sleeping_estimator():
    class Sleepy:
        def predict_proba(self, X):
            time.sleep(0.005)
            return np.ones((len(X), 2)) / 2

    row = latency_table({"sleepy": Sleepy()}, ["a"], n=20, warmup=2)["sleepy"]
    assert 4.0 <= row["median_ms"] <= 50.0 and row["p95_ms"] >= row["median_ms"]


def test_latency_table_respects_the_deadline():
    class Never:
        def predict_proba(self, X):
            raise AssertionError("must not run")

    row = latency_table({"never": Never()}, ["a"], n=5, warmup=0, deadline=Deadline(0.0))["never"]
    assert row == {"status": "skipped", "reason": "deadline"}


def test_quant_engine_helper_returns_a_name():
    assert isinstance(te._select_quant_engine(), str)
