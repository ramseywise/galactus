"""Image features and a from-scratch convolutional classifier for the synthetic documents.

Rules that keep a comparison honest (same spirit as `ml.deep.text_neural`):

- Normalisation statistics come from the rows `fit` trains on (`train_idx_`) only.
- CPU only, written as a literal, seeded, so a same-seed rerun on one machine is exact.
- Same estimator attribute contract as `NeuralTextClassifier`.
- A budget stop is not a result: use `classify_vision_fit`.
"""

from __future__ import annotations

import copy
import time
from typing import Any

import numpy as np
import torch
from sklearn.base import BaseEstimator, ClassifierMixin
from torch import nn

from ml.deep import synthetic_docs
from ml.text.baseline import train_val_split
from ml.text.compare import macro_f1


def hog_features(X: np.ndarray, cell: int = 8, bins: int = 8) -> np.ndarray:
    """Histogram of oriented gradients in numpy, for images `[n, H, W]` (any numeric dtype).

    Central-difference gradients, unsigned orientation, `bins` bins per `cell x cell` cell,
    then 2x2-cell blocks (stride one cell) each L2-normalised. A constant intensity offset
    changes nothing; a blank image gives all zeros.
    """
    a = np.asarray(X, dtype=np.float64)
    if a.ndim == 2:
        a = a[None]
    n, h, w = a.shape
    gy, gx = np.gradient(a, axis=(1, 2))
    mag = np.hypot(gx, gy)
    ang = np.mod(np.arctan2(gy, gx), np.pi)  # unsigned: 0..pi
    idx = np.minimum((ang / np.pi * bins).astype(int), bins - 1)
    cy, cx = h // cell, w // cell
    hist = np.zeros((n, cy, cx, bins))
    for b in range(bins):
        m = (mag * (idx == b))[:, : cy * cell, : cx * cell]
        hist[..., b] = m.reshape(n, cy, cell, cx, cell).sum(axis=(2, 4))
    blocks = np.stack(
        [hist[:, i : cy - 1 + i, j : cx - 1 + j] for i in (0, 1) for j in (0, 1)], axis=3
    )  # [n, cy-1, cx-1, 4, bins]
    blocks = blocks.reshape(n, cy - 1, cx - 1, 4 * bins)
    norm = np.sqrt((blocks**2).sum(axis=-1, keepdims=True) + 1e-6)
    return (blocks / norm).reshape(n, -1)


def majority_floor(y: Any, n_classes: int) -> float:
    """Macro-F1 of the constant most-frequent-class predictor on `y` (computed, not assumed)."""
    y = np.asarray(y, dtype=int)
    top = int(np.bincount(y, minlength=n_classes).argmax())
    return macro_f1(y, np.full_like(y, top), n_classes)


# ── module ───────────────────────────────────────────────────────────────────


class _ConvNet(nn.Module):
    """Three blocks of Conv2d, BatchNorm2d, ReLU, MaxPool2d, then global average pooling and Linear."""

    def __init__(self, n_classes: int, channels: tuple[int, int, int]):
        super().__init__()
        blocks: list[nn.Module] = []
        c_in = 1
        for c_out in channels:
            blocks += [
                nn.Conv2d(c_in, c_out, kernel_size=3, padding=1),
                nn.BatchNorm2d(c_out),
                nn.ReLU(),
                nn.MaxPool2d(2),
            ]
            c_in = c_out
        self.features = nn.Sequential(*blocks)
        self.out = nn.Linear(c_in, n_classes)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return self.out(self.features(x).mean(dim=(2, 3)))


# ── estimator ────────────────────────────────────────────────────────────────


class ConvDocClassifier(ClassifierMixin, BaseEstimator):
    """Small from-scratch convolutional classifier for uint8 images `[n, H, W]`.

    `__init__` stores its arguments unmodified so `sklearn.clone` rebuilds it. `fit` pins torch
    to one thread (and restores the previous count), so a same-seed rerun is exact.
    """

    def __init__(
        self,
        channels: tuple[int, int, int] = (8, 16, 32),
        epochs: int = 12,
        batch_size: int = 32,
        lr: float = 3e-3,
        weight_decay: float = 1e-4,
        augment: bool = True,
        max_shift: float = 2.0,
        max_rotation_deg: float = 3.0,
        val_fraction: float = 0.1,
        patience: int = 3,
        max_seconds: float = 3600.0,
        max_steps: int | None = None,
        random_state: int = 42,
    ):
        self.channels = channels
        self.epochs = epochs
        self.batch_size = batch_size
        self.lr = lr
        self.weight_decay = weight_decay
        self.augment = augment
        self.max_shift = max_shift
        self.max_rotation_deg = max_rotation_deg
        self.val_fraction = val_fraction
        self.patience = patience
        self.max_seconds = max_seconds
        self.max_steps = max_steps
        self.random_state = random_state

    def _tensor(self, batch: np.ndarray) -> torch.Tensor:
        a = (np.asarray(batch, dtype=np.float32) / 255.0 - self.mean_) / self.std_
        return torch.as_tensor(a, dtype=torch.float32).unsqueeze(1)

    def fit(self, X: np.ndarray, y: Any) -> ConvDocClassifier:
        X = np.asarray(X)
        self.classes_, y_idx = np.unique(np.asarray(y), return_inverse=True)
        prev_threads = torch.get_num_threads()
        torch.set_num_threads(1)
        try:
            return self._fit(X, y_idx)
        finally:
            torch.set_num_threads(prev_threads)

    def _fit(self, X: np.ndarray, y_idx: np.ndarray) -> ConvDocClassifier:
        torch.manual_seed(self.random_state)
        self.train_idx_, self.val_idx_ = train_val_split(
            y_idx, self.val_fraction, self.random_state
        )
        Xtr, Xva = X[self.train_idx_], X[self.val_idx_]
        scaled = Xtr.astype(np.float32) / 255.0
        self.mean_ = scaled.mean(axis=0)  # per-pixel, train rows only
        self.std_ = np.maximum(scaled.std(axis=0), 1e-3)
        tr_y = torch.as_tensor(y_idx[self.train_idx_])
        va_y = y_idx[self.val_idx_]
        self.n_train_ = len(Xtr)
        self.model_ = _ConvNet(len(self.classes_), tuple(self.channels))  # type: ignore[arg-type]

        opt = torch.optim.AdamW(
            self.model_.parameters(), lr=self.lr, weight_decay=self.weight_decay
        )
        loss_fn = nn.CrossEntropyLoss()
        gen = torch.Generator().manual_seed(self.random_state)
        aug_rng = np.random.default_rng(self.random_state)

        self.history_: list[dict[str, float]] = []
        self.steps_ = 0
        self.n_validations_ = 0
        self.stopped_by_budget_ = False
        self.error_reason_: str | None = None
        last_loss = 0.0
        best_f1, best_state, bad = -1.0, None, 0
        t0 = time.monotonic()
        stop = False

        for epoch in range(self.epochs):
            self.model_.train()
            order = torch.randperm(len(Xtr), generator=gen).tolist()
            losses = []
            for s in range(0, len(order), self.batch_size):
                if time.monotonic() - t0 >= self.max_seconds:  # checked after every batch
                    self.stopped_by_budget_, stop = True, True
                    break
                batch = order[s : s + self.batch_size]
                xb = Xtr[batch]
                if self.augment:
                    xb = synthetic_docs.augment_batch(
                        xb,
                        aug_rng,
                        max_shift=self.max_shift,
                        max_rotation_deg=self.max_rotation_deg,
                    )
                loss = loss_fn(self.model_(self._tensor(xb)), tr_y[batch])
                opt.zero_grad()
                loss.backward()
                opt.step()
                losses.append(loss.item())
                self.steps_ += 1
                if self.max_steps is not None and self.steps_ >= self.max_steps:
                    stop = True
                    break
            if losses:
                last_loss = float(np.mean(losses))
                if not np.isfinite(last_loss):
                    self.error_reason_ = "non-finite training loss"
                    break
            if stop:
                break
            f1 = macro_f1(va_y, self._proba(Xva).argmax(axis=1), len(self.classes_))
            self.n_validations_ += 1
            self.history_.append({"epoch": epoch, "train_loss": last_loss, "val_macro_f1": f1})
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

    def _proba(self, X: np.ndarray, batch_size: int = 256) -> np.ndarray:
        self.model_.eval()
        out = []
        with torch.no_grad():
            for s in range(0, len(X), batch_size):
                logits = self.model_(self._tensor(X[s : s + batch_size]))
                out.append(torch.softmax(logits.float(), dim=-1).numpy())
        return np.concatenate(out) if out else np.empty((0, len(self.classes_)))

    def predict_proba(self, X: np.ndarray, batch_size: int = 256) -> np.ndarray:
        return self._proba(np.asarray(X), batch_size)

    def predict(self, X: np.ndarray) -> np.ndarray:
        return self.classes_[self.predict_proba(X).argmax(axis=1)]


def classify_vision_fit(est: ConvDocClassifier) -> tuple[str, str | None]:
    """Status and reason for a fitted estimator: `ok`, `budget_stopped` or `error`."""
    if est.error_reason_:
        return "error", est.error_reason_
    if est.stopped_by_budget_ and est.n_validations_ == 0:
        return "error", "budget before first validation"
    if est.stopped_by_budget_:
        return (
            "budget_stopped",
            f"stopped by the {est.max_seconds:g}s training budget after {est.steps_} steps",
        )
    return "ok", None
