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
    pure = (X.astype(float) + 0.0)
    assert np.allclose(hog_features(pure), hog_features(pure + 30.0), atol=1e-6)
    assert np.isfinite(f).all() and np.isfinite(hog_features(shifted)).all()


def test_hog_is_finite_on_blank_image():
    blank = np.full((2, 64, 64), 255, dtype=np.uint8)
    f = hog_features(blank)
    assert np.isfinite(f).all() and np.allclose(f, 0.0)
