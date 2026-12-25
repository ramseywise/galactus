"""TF-IDF plus logistic regression, and the dedupe/split guard that keeps its score honest.

The vectoriser sits inside the pipeline, so it learns its vocabulary from the rows the
pipeline is fitted on and nothing else. `dedupe_and_check` runs before any score is
computed: a text on both sides of the split inflates a score without the model learning
anything, so it is removed and counted, and a final guard raises if one remains.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Sequence
from typing import Any

import numpy as np
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.model_selection import train_test_split
from sklearn.pipeline import Pipeline


class TextLeakageError(ValueError):
    """The same text (or its normalised form) is on both sides of a split."""


def make_tfidf_baseline(seed: int = 42) -> Pipeline:
    """Word 1-2-gram TF-IDF into a class-weighted logistic regression."""
    return Pipeline(
        [
            ("tfidf", TfidfVectorizer(sublinear_tf=True, min_df=2, ngram_range=(1, 2))),
            ("clf", LogisticRegression(max_iter=1000, class_weight="balanced", random_state=seed)),
        ]
    )


def normalise_text(text: str) -> str:
    """Lower case, punctuation removed, whitespace collapsed."""
    return " ".join(re.sub(r"[^\w\s]", " ", text.lower()).split())


def assert_no_text_leakage(train_texts: Sequence[str], test_texts: Sequence[str]) -> None:
    """Raise `TextLeakageError` when any text, exact or normalised, is on both sides."""
    exact = set(train_texts) & set(test_texts)
    if exact:
        raise TextLeakageError(
            f"{len(exact)} text(s) appear in both train and test, e.g. {sorted(exact)[0][:60]!r}"
        )
    near = {normalise_text(t) for t in train_texts} & {normalise_text(t) for t in test_texts}
    if near:
        raise TextLeakageError(f"{len(near)} normalised text(s) appear in both train and test")


def dedupe_and_check(
    train_texts: Sequence[str],
    train_y: Sequence[int],
    test_texts: Sequence[str],
    test_y: Sequence[int],
) -> tuple[list[str], np.ndarray, list[str], np.ndarray, dict[str, int]]:
    """Clean both sides, count what was removed, and prove no text crosses the split.

    Order: empty texts, then texts carrying two labels (dropped from both sides), then
    duplicates inside a side (first kept), then exact and normalised texts that cross
    from train into test (dropped from test). Returns cleaned arrays and a counts dict.
    """
    counts = {
        "empty_dropped": 0,
        "label_conflict_dropped": 0,
        "dup_train": 0,
        "dup_test": 0,
        "cross_dropped": 0,
        "near_dup_dropped": 0,
    }
    sides: list[list[tuple[str, int]]] = []
    for texts, ys in ((train_texts, train_y), (test_texts, test_y)):
        rows = []
        for t, y in zip(texts, ys, strict=True):
            if not normalise_text(t):
                counts["empty_dropped"] += 1
            else:
                rows.append((t, int(y)))
        sides.append(rows)

    labels_of: dict[str, set[int]] = defaultdict(set)
    for rows in sides:
        for t, y in rows:
            labels_of[t].add(y)
    conflicted = {t for t, ls in labels_of.items() if len(ls) > 1}
    for i, rows in enumerate(sides):
        kept = [(t, y) for t, y in rows if t not in conflicted]
        counts["label_conflict_dropped"] += len(rows) - len(kept)
        sides[i] = kept

    for i, key in ((0, "dup_train"), (1, "dup_test")):
        seen: set[str] = set()
        kept = []
        for t, y in sides[i]:
            if t in seen:
                counts[key] += 1
            else:
                seen.add(t)
                kept.append((t, y))
        sides[i] = kept

    train_set = {t for t, _ in sides[0]}
    kept = [(t, y) for t, y in sides[1] if t not in train_set]
    counts["cross_dropped"] = len(sides[1]) - len(kept)
    sides[1] = kept

    train_norm = {normalise_text(t) for t, _ in sides[0]}
    kept = [(t, y) for t, y in sides[1] if normalise_text(t) not in train_norm]
    counts["near_dup_dropped"] = len(sides[1]) - len(kept)
    sides[1] = kept

    tr_x = [t for t, _ in sides[0]]
    te_x = [t for t, _ in sides[1]]
    assert_no_text_leakage(tr_x, te_x)
    return (
        tr_x,
        np.asarray([y for _, y in sides[0]], dtype=int),
        te_x,
        np.asarray([y for _, y in sides[1]], dtype=int),
        counts,
    )


def train_val_split(
    y: Sequence[int], val_fraction: float, random_state: int
) -> tuple[np.ndarray, np.ndarray]:
    """Positions of the fit rows and the validation rows, drawn from `y` only.

    Stratified when every class has at least two rows, plain random otherwise. Both
    the encoder and the baseline call this, so they see the same rows (amendment X4).
    """
    y = np.asarray(y)
    idx = np.arange(len(y))
    _, class_counts = np.unique(y, return_counts=True)
    stratify: Any = (
        y if class_counts.min() >= 2 and int(len(y) * val_fraction) >= len(class_counts) else None
    )
    tr, va = train_test_split(
        idx, test_size=val_fraction, random_state=random_state, stratify=stratify
    )
    return np.sort(tr), np.sort(va)
