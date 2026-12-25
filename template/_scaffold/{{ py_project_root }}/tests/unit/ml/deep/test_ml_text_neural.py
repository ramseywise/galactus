"""Embedding-bag and GRU text classifiers: vocab leakage, learning, determinism, packing."""

from __future__ import annotations

import numpy as np
import pytest

torch = pytest.importorskip("torch")

from ml.deep.text_encoder import classify_fit  # noqa: E402
from ml.deep.text_neural import (  # noqa: E402
    NeuralTextClassifier,
    assert_vocab_from_fit_only,
    build_vocab,
    encode,
    probe_epoch_seconds,
    tokenize,
)
from ml.text.baseline import train_val_split  # noqa: E402
from ml.text.compare import check_learning  # noqa: E402

OWN = {0: "alpha beta", 1: "gamma delta", 2: "omega sigma"}
COMMON = ["the", "a", "of", "to", "and"]


def synth(n: int = 200, seed: int = 0) -> tuple[list[str], np.ndarray]:
    rng = np.random.default_rng(seed)
    xs, ys = [], []
    for i in range(n):
        c = i % 3
        words = OWN[c].split() + list(rng.choice(COMMON, 4))
        rng.shuffle(words)
        xs.append(" ".join(words))
        ys.append(c)
    return xs, np.asarray(ys)


# ── vocabulary and leakage ───────────────────────────────────────────────────


def test_tokenize_and_special_ids():
    assert tokenize("Don't PANIC, 42!") == ["don't", "panic", "42"]
    v = build_vocab(["a a b b c"], min_count=2)
    assert v["[PAD]"] == 0 and v["[UNK]"] == 1 and "c" not in v


def test_vocab_word_only_in_held_out_is_unk():
    fit = ["red red blue blue", "red blue"]
    held = ["zebra zebra", "zebra"]
    v = build_vocab(fit)
    assert "zebra" not in v
    assert encode(["zebra"], v, 8) == [[1]]
    assert_vocab_from_fit_only(v, fit, held)


def test_leakage_check_catches_an_all_rows_vocab():
    fit = ["red red blue blue", "red blue"]
    held = ["zebra zebra", "zebra"]
    leaky = build_vocab(fit + held)
    assert "zebra" in leaky
    with pytest.raises(ValueError, match="not supported by the fit rows"):
        assert_vocab_from_fit_only(leaky, fit, held)


@pytest.mark.parametrize("arch", ["bag", "gru"])
def test_fitted_vocab_is_fit_rows_only(arch):
    x, y = synth(120)
    est = NeuralTextClassifier(arch=arch, epochs=1, random_state=1).fit(x, y)
    fit_texts = [x[i] for i in est.train_idx_]
    other = [x[i] for i in est.val_idx_]
    assert_vocab_from_fit_only(est.vocab_, fit_texts, other)


def test_empty_text_does_not_crash():
    assert encode([""], build_vocab(["a a"]), 8) == [[1]]
    x, y = synth(90)
    est = NeuralTextClassifier(arch="gru", epochs=1).fit(x, y)
    assert est.predict_proba([""]).shape == (1, 3)


# ── learning, determinism, split, budget ─────────────────────────────────────


@pytest.mark.parametrize("arch", ["bag", "gru"])
def test_each_arch_learns_a_synthetic_set(arch):
    x, y = synth(200)
    est = NeuralTextClassifier(arch=arch, epochs=10, batch_size=16, lr=1e-2, random_state=0)
    est.fit(x[:150], y[:150])
    pred = est.predict_proba(x[150:]).argmax(axis=1)
    learn = check_learning(y[150:], pred, 3, est.first_loss_, est.last_loss_)
    assert learn["passed"], learn
    assert classify_fit(est) == ("ok", None)


@pytest.mark.parametrize("arch", ["bag", "gru"])
def test_same_seed_gives_identical_probabilities(arch):
    x, y = synth(90)
    a = NeuralTextClassifier(arch=arch, epochs=2, random_state=3).fit(x, y).predict_proba(x[:20])
    b = NeuralTextClassifier(arch=arch, epochs=2, random_state=3).fit(x, y).predict_proba(x[:20])
    np.testing.assert_array_equal(a, b)


@pytest.mark.parametrize("arch", ["bag", "gru"])
def test_split_equals_train_val_split(arch):
    x, y = synth(90)
    est = NeuralTextClassifier(arch=arch, epochs=1, random_state=5, val_fraction=0.2).fit(x, y)
    tr, va = train_val_split(y, 0.2, 5)
    assert np.array_equal(est.train_idx_, tr) and np.array_equal(est.val_idx_, va)


@pytest.mark.parametrize("arch", ["bag", "gru"])
def test_zero_budget_is_an_error_status(arch):
    x, y = synth(60)
    est = NeuralTextClassifier(arch=arch, max_seconds=0.0).fit(x, y)
    assert classify_fit(est) == ("error", "budget before first validation")


def test_gru_loss_is_finite_on_a_long_text():
    x, y = synth(60)
    x[0] = " ".join(["alpha beta the"] * 140)  # ~420 tokens, cut to 32
    est = NeuralTextClassifier(arch="gru", max_length=32, epochs=2).fit(x, y)
    assert est.error_reason_ is None and np.isfinite(est.last_loss_)
    assert np.isfinite(est.predict_proba(x[:5])).all()


def test_gru_padding_does_not_change_one_texts_output():
    x, y = synth(60)
    est = NeuralTextClassifier(arch="gru", epochs=1).fit(x, y)
    short, long_ = "alpha the", " ".join(["gamma the of"] * 20)
    alone = est.predict_proba([short])[0]
    padded = est.predict_proba([short, long_])[0]
    np.testing.assert_allclose(alone, padded, atol=1e-6)


def test_probe_returns_positive_seconds():
    x, y = synth(90)
    assert probe_epoch_seconds(x, y, "bag", n_steps=3, batch_size=16) > 0
