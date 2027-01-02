"""Synthetic document images: generator, split disjointness, folder loader, augmentation."""

from __future__ import annotations

import numpy as np
import pytest

from ml.deep import synthetic_docs as sd


def test_same_seed_identical_and_different_seed_differs():
    a, ya, ka = sd.make_documents(16, seed=3)
    b, yb, kb = sd.make_documents(16, seed=3)
    c, _, _ = sd.make_documents(16, seed=4)
    assert np.array_equal(a, b) and np.array_equal(ya, yb) and ka == kb
    assert not np.array_equal(a, c)


def test_shape_dtype_and_balanced_classes():
    X, y, keys = sd.make_documents(40, seed=0, size=48)
    assert X.shape == (40, 48, 48) and X.dtype == np.uint8
    assert len(keys) == 40
    counts = np.bincount(y, minlength=len(sd.CLASSES))
    assert counts.tolist() == [10, 10, 10, 10]


def test_split_seeds_are_distinct():
    s = sd.split_seeds(0)
    assert len(set(s)) == 3


def test_assert_splits_disjoint_passes_on_split_seeds():
    tr, va, te = sd.split_seeds(0)
    Xtr, _, ktr = sd.make_documents(30, tr)
    Xva, _, kva = sd.make_documents(30, va)
    Xte, _, kte = sd.make_documents(30, te)
    sd.assert_splits_disjoint(
        layout_keys={"train": ktr, "val": kva, "test": kte}, train=Xtr, val=Xva, test=Xte
    )


def test_assert_splits_disjoint_red_on_shared_seed():
    Xa, _, _ = sd.make_documents(20, seed=7)
    Xb, _, _ = sd.make_documents(20, seed=7)
    with pytest.raises(ValueError, match="share"):
        sd.assert_splits_disjoint(train=Xa, test=Xb)


def test_assert_splits_disjoint_red_on_layout_key_collision():
    Xa, _, ka = sd.make_documents(20, seed=1)
    Xb, _, kb = sd.make_documents(20, seed=2)
    kb = list(kb)
    kb[3] = ka[5]  # pixels differ, layout key shared
    with pytest.raises(ValueError, match="layout"):
        sd.assert_splits_disjoint(layout_keys={"a": ka, "b": kb}, a=Xa, b=Xb)


def test_layout_keys_vary_within_a_split():
    _, _, keys = sd.make_documents(60, seed=11)
    assert len(set(keys)) == 60  # continuous layouts: no finite template set


# ── folder loader and augmentation ───────────────────────────────────────────


def test_folder_dataset_roundtrip_and_train_only_augmentation(tmp_path):
    X, y, _ = sd.make_documents(24, seed=5)
    sd.write_folder_dataset(tmp_path, X, y)
    ds = sd.FolderImageDataset(tmp_path)
    assert list(ds.classes_) == sorted(sd.CLASSES)
    assert len(ds) == 24
    img, _label = ds[0]
    assert img.dtype == np.uint8 and img.shape == X.shape[1:]
    X2, y2 = ds.load_all()
    # same multiset of (class name, image) pairs as what was written
    written = sorted((sd.CLASSES[int(c)], a.tobytes()) for a, c in zip(X, y, strict=True))
    loaded = sorted((ds.classes_[int(c)], a.tobytes()) for a, c in zip(X2, y2, strict=True))
    assert written == loaded
    before = X2.copy()
    aug = sd.augment_batch(X2, np.random.default_rng(0))
    assert not np.array_equal(aug, X2)
    assert np.array_equal(X2, before)  # source untouched


def test_folder_dataset_ignores_non_class_files(tmp_path):
    X, y, _ = sd.make_documents(8, seed=5)
    sd.write_folder_dataset(tmp_path, X, y)
    (tmp_path / "README.txt").write_text("not a class")
    assert len(sd.FolderImageDataset(tmp_path).classes_) == len(sd.CLASSES)


def test_augment_batch_does_not_mutate_and_is_seeded():
    X, _, _ = sd.make_documents(12, seed=2)
    before = X.copy()
    a = sd.augment_batch(X, np.random.default_rng(9))
    b = sd.augment_batch(X, np.random.default_rng(9))
    c = sd.augment_batch(X, np.random.default_rng(10))
    assert np.array_equal(X, before)
    assert np.array_equal(a, b)
    assert not np.array_equal(a, c)
    assert a.dtype == np.uint8 and a.shape == X.shape


# ── frozen difficulty ────────────────────────────────────────────────────────


def test_difficulty_scaling_rules():
    base = sd.Difficulty(
        noise_sigma=24,
        max_rotation_deg=6,
        blur_sigma=1.0,
        position_jitter=4,
        shared_header_prob=0.3,
    )
    d = sd.scale_difficulty(base, 2.5)
    assert d.shared_header_prob == pytest.approx(0.75)
    assert isinstance(d.position_jitter, int) and d.position_jitter == 10
    assert sd.scale_difficulty(base, 4.0).shared_header_prob == 0.9  # capped


def test_difficulty_frozen_constants_are_pinned():
    # An edit to either value must be justified in the plan (calibration record, amendment C4).
    assert sd.Difficulty(60.0, 15.0, 2.5, 10, 0.75) == sd.DEFAULT_DIFFICULTY
    assert sd.CALIBRATION_CANDIDATES[-1] == sd.DEFAULT_DIFFICULTY
    assert sd.difficulty_fingerprint() == FINGERPRINT


FINGERPRINT = "37510cd3ed1e6c65730885503d96d7e9f3728c6f"
