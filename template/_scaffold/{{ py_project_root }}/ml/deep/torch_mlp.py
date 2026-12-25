"""A small tabular MLP as an sklearn-compatible classifier.

It is a comparison row, not a candidate to win: trees usually beat a network on
tabular data of this size, and this class exists so that claim is measured on the same
folds as everything else. It does exactly one job, the training loop.

What it deliberately does not do:

- No preprocessing. Scaling and one-hot encoding happen inside the pipeline's column
  transformer, fitted per fold; anything fitted here on the rows it is given would
  still be inside the fold, but a second place that learns statistics is a second place
  that can leak.
- No device choice. CPU only, written as a literal: a same-seed rerun is exact on CPU
  and differs by up to 0.58 in predicted probability between CPU and MPS.
- No loss weighting. Every registered classifier is unweighted today (see
  `test_no_registered_classifier_weights_classes`), so the rows stay comparable.
- No scheduler and no gradient clipping.

Early stopping draws its validation rows from the rows `fit` was given, never from a
wider frame, and `fit` always builds a fresh network from the seed (no warm start).
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import numpy as np
import torch
from sklearn.base import BaseEstimator, ClassifierMixin
from sklearn.model_selection import train_test_split
from torch import nn

# Weights are regenerated from code and never committed; the template `.gitignore`
# carries this exact (anchored) path.
DEFAULT_CHECKPOINT_DIR = Path("models") / "checkpoints"


class TorchMLPClassifier(ClassifierMixin, BaseEstimator):
    """Binary MLP: Linear-ReLU-Dropout blocks, one logit, AdamW, early stopping.

    `__init__` stores its arguments unmodified so `sklearn.clone` rebuilds it.
    `fit` carves `val_fraction` of the given rows (stratified) for early stopping,
    so the network trains on `1 - val_fraction` of them.
    """

    def __init__(
        self,
        hidden: tuple[int, ...] = (64, 32),
        dropout: float = 0.1,
        lr: float = 1e-3,
        weight_decay: float = 1e-4,
        batch_size: int = 256,
        max_epochs: int = 60,
        patience: int = 5,
        val_fraction: float = 0.15,
        random_state: int = 42,
    ):
        self.hidden = hidden
        self.dropout = dropout
        self.lr = lr
        self.weight_decay = weight_decay
        self.batch_size = batch_size
        self.max_epochs = max_epochs
        self.patience = patience
        self.val_fraction = val_fraction
        self.random_state = random_state

    # ── network ──────────────────────────────────────────────────────────────

    def _build(self, n_features: int) -> nn.Sequential:
        layers: list[nn.Module] = []
        width = n_features
        for units in self.hidden:
            layers += [nn.Linear(width, units), nn.ReLU(), nn.Dropout(self.dropout)]
            width = units
        layers.append(nn.Linear(width, 1))
        return nn.Sequential(*layers)

    # ── fit / predict ────────────────────────────────────────────────────────

    def fit(self, X, y):
        x = np.asarray(X, dtype=np.float32)
        labels = np.asarray(y)
        classes, encoded = np.unique(labels, return_inverse=True)
        if len(classes) != 2:
            raise ValueError(f"TorchMLPClassifier is binary; got {len(classes)} classes")
        self.classes_ = classes
        self.n_features_in_ = x.shape[1]

        # A fresh network from the seed on every call: nothing carries between fits.
        torch.manual_seed(self.random_state)
        rng = np.random.default_rng(self.random_state)
        device = torch.device("cpu")
        net = self._build(x.shape[1]).to(device)

        positions = np.arange(len(x))
        counts = np.bincount(encoded, minlength=2)
        train_idx, val_idx = train_test_split(
            positions,
            test_size=self.val_fraction,
            stratify=encoded if counts.min() >= 2 else None,
            random_state=self.random_state,
        )
        self.val_idx_ = val_idx

        x_train = torch.from_numpy(x[train_idx]).to(device)
        y_train = torch.from_numpy(encoded[train_idx].astype(np.float32)).to(device)
        x_val = torch.from_numpy(x[val_idx]).to(device)
        y_val = torch.from_numpy(encoded[val_idx].astype(np.float32)).to(device)

        loss_fn = nn.BCEWithLogitsLoss()
        optimiser = torch.optim.AdamW(net.parameters(), lr=self.lr, weight_decay=self.weight_decay)

        history: list[dict[str, float]] = []
        best_loss = np.inf
        best_epoch = 0
        best_state = copy.deepcopy(net.state_dict())
        stale = 0
        for epoch in range(1, self.max_epochs + 1):
            net.train()
            order = rng.permutation(len(x_train))
            total = 0.0
            for start in range(0, len(order), self.batch_size):
                batch = torch.from_numpy(order[start : start + self.batch_size])
                optimiser.zero_grad()
                loss = loss_fn(net(x_train[batch]).squeeze(1), y_train[batch])
                loss.backward()
                optimiser.step()
                total += loss.item() * len(batch)
            net.eval()
            with torch.no_grad():
                val_loss = float(loss_fn(net(x_val).squeeze(1), y_val))
            history.append({"train_loss": total / len(order), "val_loss": val_loss})
            if val_loss < best_loss - 1e-9:
                best_loss, best_epoch, stale = val_loss, epoch, 0
                best_state = copy.deepcopy(net.state_dict())
            else:
                stale += 1
                if stale >= self.patience:
                    break

        net.load_state_dict(best_state)
        net.eval()
        self.net_ = net
        self.history_ = history
        self.best_epoch_ = best_epoch
        self.epochs_run_ = len(history)
        return self

    def predict_proba(self, X) -> np.ndarray:
        x = torch.from_numpy(np.asarray(X, dtype=np.float32))
        self.net_.eval()
        with torch.no_grad():
            positive = torch.sigmoid(self.net_(x).squeeze(1)).numpy().astype(np.float64)
        return np.column_stack([1.0 - positive, positive])

    def predict(self, X) -> np.ndarray:
        return self.classes_[(self.predict_proba(X)[:, 1] >= 0.5).astype(int)]

    # ── checkpoints ──────────────────────────────────────────────────────────
    # A `state_dict` plus the constructor parameters, never a pickled module: a
    # pickled module is tied to this class path and breaks on a rename.

    def save_checkpoint(self, path: str | Path | None = None) -> Path:
        target = Path(path) if path is not None else DEFAULT_CHECKPOINT_DIR / "mlp.pt"
        target.parent.mkdir(parents=True, exist_ok=True)
        torch.save(
            {
                "params": self.get_params(),
                "classes": self.classes_.tolist(),
                "n_features": int(self.n_features_in_),
                "state": self.net_.state_dict(),
            },
            target,
        )
        return target

    @classmethod
    def load_checkpoint(cls, path: str | Path) -> TorchMLPClassifier:
        payload: dict[str, Any] = torch.load(Path(path), map_location="cpu", weights_only=True)
        params = dict(payload["params"])
        params["hidden"] = tuple(params["hidden"])
        est = cls(**params)
        est.classes_ = np.asarray(payload["classes"])
        est.n_features_in_ = payload["n_features"]
        est.net_ = est._build(est.n_features_in_)
        est.net_.load_state_dict(payload["state"])
        est.net_.eval()
        return est


def remove_checkpoints(directory: str | Path = DEFAULT_CHECKPOINT_DIR) -> int:
    """Delete every `*.pt` file in `directory`; returns how many were removed."""
    root = Path(directory)
    if not root.is_dir():
        return 0
    files = list(root.glob("*.pt"))
    for file in files:
        file.unlink()
    return len(files)
