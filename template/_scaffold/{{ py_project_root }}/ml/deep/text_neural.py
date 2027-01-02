"""From-scratch neural text classifiers: an embedding bag and a GRU, as comparison rows.

Token ids in, class probabilities out, no pretrained weights and no download. They exist so
a text comparison has honest neural baselines between TF-IDF and a fine-tuned transformer.
Expect them at or below TF-IDF on small corpora; that is a result, not a bug to tune away.

Rules that keep a comparison honest:

- The vocabulary is built from the rows `fit` trains on (`train_idx_`) only, never from the
  validation or test rows. `assert_vocab_from_fit_only` is the check.
- CPU only, written as a literal, seeded, so a same-seed rerun is exact.
- Same estimator attribute contract as `ml.deep.text_encoder.TorchTextClassifier`, so
  `classify_fit`, `check_learning`, `latency_table` and `paired_bootstrap` apply unchanged.
- A budget stop is not a result: use `ml.deep.text_encoder.classify_fit`.
"""

from __future__ import annotations

import copy
import re
import time
from collections import Counter
from collections.abc import Sequence
from typing import Any

import numpy as np
import torch
from sklearn.base import BaseEstimator, ClassifierMixin
from torch import nn

from ml.text.baseline import train_val_split
from ml.text.compare import macro_f1

PAD, UNK = "[PAD]", "[UNK]"
_TOKEN = re.compile(r"[a-z0-9']+")


# ── tokeniser and vocabulary ─────────────────────────────────────────────────


def tokenize(text: str) -> list[str]:
    return _TOKEN.findall(text.lower())


def build_vocab(
    fit_texts: Sequence[str], min_count: int = 2, max_size: int = 30000
) -> dict[str, int]:
    """Word -> id from the fit rows only; `[PAD]` is 0 and `[UNK]` is 1."""
    counts: Counter[str] = Counter()
    for t in fit_texts:
        counts.update(tokenize(t))
    words = [w for w, c in counts.most_common() if c >= min_count][: max(0, max_size - 2)]
    vocab = {PAD: 0, UNK: 1}
    for w in sorted(words):
        vocab[w] = len(vocab)
    return vocab


def encode(texts: Sequence[str], vocab: dict[str, int], max_length: int) -> list[list[int]]:
    """Id lists cut to `max_length`; a text with no tokens becomes one `[UNK]`."""
    out = []
    for t in texts:
        ids = [vocab.get(w, 1) for w in tokenize(t)[:max_length]]
        out.append(ids or [1])
    return out


def assert_vocab_from_fit_only(
    vocab: dict[str, int], fit_texts: Sequence[str], other_texts: Sequence[str], min_count: int = 2
) -> None:
    """Raise when `vocab` holds a word that only the other (val/test) rows would supply."""
    expected = build_vocab(fit_texts, min_count=min_count, max_size=len(vocab))
    leaked = sorted(set(vocab) - set(expected))
    if leaked:
        raise ValueError(
            f"vocab has {len(leaked)} words not supported by the fit rows: {leaked[:5]}"
        )


# ── modules ──────────────────────────────────────────────────────────────────


class _BagNet(nn.Module):
    def __init__(self, vocab_size: int, n_classes: int, emb_dim: int):
        super().__init__()
        self.emb = nn.EmbeddingBag(vocab_size, emb_dim, mode="mean", padding_idx=0)
        self.out = nn.Linear(emb_dim, n_classes)

    def forward(self, batch: list[list[int]]) -> torch.Tensor:
        flat = torch.as_tensor([i for ids in batch for i in ids], dtype=torch.long)
        lengths = torch.as_tensor([len(ids) for ids in batch], dtype=torch.long)
        offsets = torch.cumsum(lengths, 0) - lengths
        return self.out(self.emb(flat, offsets))


class _GRUNet(nn.Module):
    def __init__(self, vocab_size: int, n_classes: int, emb_dim: int, hidden: int):
        super().__init__()
        self.emb = nn.Embedding(vocab_size, emb_dim, padding_idx=0)
        self.rnn = nn.GRU(emb_dim, hidden, batch_first=True)
        self.out = nn.Linear(hidden, n_classes)

    def forward(self, batch: list[list[int]]) -> torch.Tensor:
        lengths = torch.as_tensor([len(ids) for ids in batch], dtype=torch.long)
        padded = torch.zeros(len(batch), int(lengths.max()), dtype=torch.long)
        for r, ids in enumerate(batch):
            padded[r, : len(ids)] = torch.as_tensor(ids, dtype=torch.long)
        packed = nn.utils.rnn.pack_padded_sequence(
            self.emb(padded), lengths, batch_first=True, enforce_sorted=False
        )
        _, h_n = self.rnn(packed)  # h_n: (layers, batch, hidden); the true last step per text
        return self.out(h_n[-1])


# ── estimator ────────────────────────────────────────────────────────────────


class NeuralTextClassifier(ClassifierMixin, BaseEstimator):
    """`arch="bag"` (mean embedding) or `arch="gru"` over whitespace-regex tokens.

    `__init__` stores its arguments unmodified so `sklearn.clone` rebuilds it.
    """

    def __init__(
        self,
        arch: str = "bag",
        max_length: int = 64,
        epochs: int = 8,
        batch_size: int = 32,
        lr: float = 3e-3,
        weight_decay: float = 0.0,
        emb_dim: int = 64,
        hidden: int = 64,
        clip: float = 1.0,
        min_count: int = 2,
        val_fraction: float = 0.1,
        patience: int = 2,
        max_seconds: float = 3600.0,
        max_steps: int | None = None,
        random_state: int = 42,
    ):
        self.arch = arch
        self.max_length = max_length
        self.epochs = epochs
        self.batch_size = batch_size
        self.lr = lr
        self.weight_decay = weight_decay
        self.emb_dim = emb_dim
        self.hidden = hidden
        self.clip = clip
        self.min_count = min_count
        self.val_fraction = val_fraction
        self.patience = patience
        self.max_seconds = max_seconds
        self.max_steps = max_steps
        self.random_state = random_state

    def _make_model(self, vocab_size: int, n_classes: int) -> nn.Module:
        if self.arch == "bag":
            return _BagNet(vocab_size, n_classes, self.emb_dim)
        if self.arch == "gru":
            return _GRUNet(vocab_size, n_classes, self.emb_dim, self.hidden)
        raise ValueError(f"arch must be 'bag' or 'gru', got {self.arch!r}")

    def fit(self, X: Sequence[str], y: Sequence[Any]) -> NeuralTextClassifier:
        texts = list(X)
        self.classes_, y_idx = np.unique(np.asarray(y), return_inverse=True)
        torch.manual_seed(self.random_state)
        self.train_idx_, self.val_idx_ = train_val_split(
            y_idx, self.val_fraction, self.random_state
        )
        tr_texts = [texts[i] for i in self.train_idx_]
        self.vocab_ = build_vocab(tr_texts, min_count=self.min_count)  # never texts, never test
        tr_ids = encode(tr_texts, self.vocab_, self.max_length)
        va_ids = encode([texts[i] for i in self.val_idx_], self.vocab_, self.max_length)
        tr_y = torch.as_tensor(y_idx[self.train_idx_])
        va_y = y_idx[self.val_idx_]
        self.n_train_ = len(tr_ids)
        self.model_ = self._make_model(len(self.vocab_), len(self.classes_))

        opt = torch.optim.AdamW(
            self.model_.parameters(), lr=self.lr, weight_decay=self.weight_decay
        )
        loss_fn = nn.CrossEntropyLoss()
        gen = torch.Generator().manual_seed(self.random_state)

        self.history_: list[dict[str, float]] = []
        self.step_seconds_: list[float] = []
        self.steps_ = 0
        self.n_validations_ = 0
        self.stopped_by_budget_ = False
        self.error_reason_: str | None = None
        self.first_loss_: float | None = None
        self.last_loss_: float | None = None
        best_f1, best_state, bad = -1.0, None, 0
        t0 = time.monotonic()
        stop = False

        for epoch in range(self.epochs):
            self.model_.train()
            order = torch.randperm(len(tr_ids), generator=gen).tolist()
            losses = []
            for s in range(0, len(order), self.batch_size):
                if time.monotonic() - t0 >= self.max_seconds:
                    self.stopped_by_budget_, stop = True, True
                    break
                step_start = time.monotonic()
                batch = order[s : s + self.batch_size]
                loss = loss_fn(self.model_([tr_ids[i] for i in batch]), tr_y[batch])
                opt.zero_grad()
                loss.backward()
                torch.nn.utils.clip_grad_norm_(self.model_.parameters(), self.clip)
                opt.step()
                losses.append(loss.item())
                self.steps_ += 1
                self.step_seconds_.append(time.monotonic() - step_start)
                if self.max_steps is not None and self.steps_ >= self.max_steps:
                    stop = True
                    break
            if losses:
                mean_loss = float(np.mean(losses))
                self.first_loss_ = mean_loss if self.first_loss_ is None else self.first_loss_
                self.last_loss_ = mean_loss
                if not np.isfinite(mean_loss):
                    self.error_reason_ = "non-finite training loss"
                    break
            if stop:
                break
            pred = self._proba_ids(va_ids).argmax(axis=1)
            f1 = macro_f1(va_y, pred, len(self.classes_))
            self.n_validations_ += 1
            self.history_.append(
                {"epoch": epoch, "train_loss": self.last_loss_ or 0.0, "val_macro_f1": f1}
            )
            if f1 > best_f1:
                best_f1, bad = f1, 0
                best_state = copy.deepcopy(self.model_.state_dict())
            else:
                bad += 1
                if bad > self.patience:
                    break
        if best_state is not None:
            self.model_.load_state_dict(best_state)
        self.best_val_macro_f1_ = best_f1 if best_state is not None else None
        self.fit_seconds_ = time.monotonic() - t0
        self.model_.eval()
        return self

    def _proba_ids(self, ids: list[list[int]], batch_size: int = 256) -> np.ndarray:
        self.model_.eval()
        out = []
        with torch.no_grad():
            for s in range(0, len(ids), batch_size):
                logits = self.model_(ids[s : s + batch_size])
                out.append(torch.softmax(logits.float(), dim=-1).numpy())
        return np.concatenate(out) if out else np.empty((0, len(self.classes_)))

    def predict_proba(self, X: Sequence[str], batch_size: int = 256) -> np.ndarray:
        return self._proba_ids(encode(list(X), self.vocab_, self.max_length), batch_size)

    def predict(self, X: Sequence[str]) -> np.ndarray:
        return self.classes_[self.predict_proba(X).argmax(axis=1)]


def probe_epoch_seconds(
    X: Sequence[str], y: Sequence[Any], arch: str, n_steps: int = 20, **kwargs: Any
) -> float:
    """Projected seconds per epoch: median step time on the first steps times steps per epoch."""
    est = NeuralTextClassifier(
        arch=arch, epochs=1, max_steps=n_steps, max_seconds=float("inf"), **kwargs
    )
    est.fit(X, y)
    steps_epoch = max(1, -(-est.n_train_ // est.batch_size))
    return float(np.median(est.step_seconds_)) * steps_epoch
