"""TF-IDF baseline, dedupe and split guard, offline loader. No torch."""

from __future__ import annotations

import numpy as np
import pytest
from sklearn.metrics import f1_score

from ml.text import data as text_data
from ml.text.baseline import (
    TextLeakageError,
    assert_no_text_leakage,
    dedupe_and_check,
    make_tfidf_baseline,
    normalise_text,
    train_val_split,
)
from ml.text.compare import macro_f1


def _toy(n_per_class: int = 30, seed: int = 0):
    rng = np.random.default_rng(seed)
    vocab = {0: ["apple", "pear", "plum"], 1: ["car", "bus", "train"], 2: ["red", "blue", "green"]}
    common = ["the", "a", "of", "and"]
    texts, ys = [], []
    for c, words in vocab.items():
        for i in range(n_per_class):
            picks = list(rng.choice(words, 3)) + list(rng.choice(common, 2)) + [f"u{c}{i}"]
            texts.append(" ".join(picks))
            ys.append(c)
    return texts, np.array(ys)


def test_cross_side_duplicates_are_dropped_and_counted():
    tr = ["alpha beta", "gamma delta", "eps zeta"]
    te = ["alpha beta", "gamma delta", "new text here"]
    _, _, te_x, _, counts = dedupe_and_check(tr, [0, 1, 0], te, [0, 1, 1])
    assert "alpha beta" not in te_x and "gamma delta" not in te_x
    assert counts["cross_dropped"] == 2


def test_guard_raises_on_hand_built_leak():
    with pytest.raises(TextLeakageError):
        assert_no_text_leakage(["same text"], ["same text", "other"])


def test_guard_raises_on_normalised_leak():
    with pytest.raises(TextLeakageError):
        assert_no_text_leakage(["Same  Text!"], ["same text"])


def test_label_conflict_is_dropped_and_counted():
    tr = ["dup text", "dup text", "solid one", "solid two"]
    ytr = [0, 1, 0, 1]
    tr_x, _, te_x, _, counts = dedupe_and_check(tr, ytr, ["dup text", "fresh"], [0, 1])
    assert "dup text" not in tr_x and "dup text" not in te_x
    assert counts["label_conflict_dropped"] == 3


def test_normalised_duplicate_across_sides_is_dropped():
    _, _, te_x, _, counts = dedupe_and_check(
        ["Hello, World!"], [0], ["hello world", "other words"], [0, 1]
    )
    assert te_x == ["other words"]
    assert counts["near_dup_dropped"] == 1 and counts["cross_dropped"] == 0


def test_empty_and_within_side_duplicates_counted():
    tr_x, _, te_x, _, counts = dedupe_and_check(
        ["a b", "a b", "  ", "c d"], [0, 0, 1, 1], ["x y", "x y", "!!!"], [0, 0, 1]
    )
    assert counts["empty_dropped"] == 2 and counts["dup_train"] == 1 and counts["dup_test"] == 1
    assert tr_x == ["a b", "c d"] and te_x == ["x y"]


def test_vectoriser_vocabulary_comes_from_train_rows_only():
    tr = ["cat sat mat", "cat sat hat", "dog ran far", "dog ran fast"]
    pipe = make_tfidf_baseline().fit(tr, [0, 0, 1, 1])
    pipe.predict(["zebrafruit zebrafruit cat"])
    assert "zebrafruit" not in pipe[0].vocabulary_


def test_baseline_beats_majority_on_three_classes():
    x, y = _toy()
    order = np.random.default_rng(1).permutation(len(x))
    cut = 60
    tr, te = order[:cut], order[cut:]
    pipe = make_tfidf_baseline().fit([x[i] for i in tr], y[tr])
    pred = pipe.predict([x[i] for i in te])
    assert f1_score(y[te], pred, average="macro") > 0.9
    majority = np.full(len(te), np.bincount(y[tr]).argmax())
    assert f1_score(y[te], majority, average="macro", zero_division=0) < 0.3


def test_fast_macro_f1_matches_sklearn_with_absent_class():
    yt = np.array([0, 0, 1, 1, 2, 2, 2])
    yp = np.array([0, 1, 1, 1, 2, 0, 2])
    ref = f1_score(yt, yp, average="macro", labels=list(range(4)), zero_division=0)
    assert macro_f1(yt, yp, 4) == pytest.approx(ref)


def test_normalise_text():
    assert normalise_text("  Hi,   THERE! ") == "hi there"


def test_train_val_split_is_disjoint_and_deterministic():
    y = np.repeat([0, 1, 2], 20)
    a = train_val_split(y, 0.2, 7)
    b = train_val_split(y, 0.2, 7)
    assert set(a[0]).isdisjoint(a[1]) and len(a[0]) + len(a[1]) == 60
    assert all((u == v).all() for u, v in zip(a, b, strict=True))
    assert np.bincount(y[a[1]]).min() > 0


def test_loader_never_asks_to_download(monkeypatch, tmp_path):
    seen = {}

    class B:
        data, target, target_names = ["a"], [0], ["c"]

    def spy(**kw):
        seen.update(kw)
        return B()

    monkeypatch.setattr(text_data, "fetch_20newsgroups", spy)
    text_data.load_newsgroups(tmp_path, "train")
    assert seen["download_if_missing"] is False


def test_missing_cache_is_an_error_not_a_fetch(monkeypatch, tmp_path):
    calls = []
    real = text_data.fetch_20newsgroups

    def spy(**kw):
        calls.append(kw)
        return real(**kw)

    monkeypatch.setattr(text_data, "fetch_20newsgroups", spy)
    with pytest.raises(text_data.MissingDataError, match="data: missing"):
        text_data.load_newsgroups(tmp_path, "train")
    assert calls and calls[0]["download_if_missing"] is False
    assert not any(tmp_path.iterdir())
