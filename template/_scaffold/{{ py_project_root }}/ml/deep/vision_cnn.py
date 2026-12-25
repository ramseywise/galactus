"""Image features and a from-scratch convolutional classifier for the synthetic documents.

Rules that keep a comparison honest (same spirit as `ml.deep.text_neural`):

- Normalisation statistics come from the rows `fit` trains on (`train_idx_`) only.
- CPU only, written as a literal, seeded, so a same-seed rerun on one machine is exact.
- Same estimator attribute contract as `NeuralTextClassifier`.
- A budget stop is not a result: use `classify_vision_fit`.
"""

from __future__ import annotations

import numpy as np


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
