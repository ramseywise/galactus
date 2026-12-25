"""Synthetic document images drawn in code: four classes, no files, no download.

Pure numpy and `scipy.ndimage`. Every image draws its own layout parameters (block counts,
positions, sizes, rule spacing) from a per-class continuous distribution, so there is no
finite template set that could be memorised across splits. `make_documents` returns a hash of
each image's rounded layout parameters (`layout_keys`) so a test can show that no layout is
shared between splits, beside the pixel hashes.

Images are stored as `.npy` arrays in class sub-folders (`write_folder_dataset`,
`FolderImageDataset`): no image-file decoding library is involved.

Difficulty is frozen as `DEFAULT_DIFFICULTY`, chosen by `calibrate`-style scoring of a
non-deep baseline alone, before any convolutional model existed (see the plan's Execute log).
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from scipy import ndimage

CLASSES: tuple[str, ...] = ("invoice", "letter", "form", "receipt")


@dataclass(frozen=True)
class Difficulty:
    """Knobs that make the task harder: noise, tilt, blur, element jitter, shared header."""

    noise_sigma: float = 24.0
    max_rotation_deg: float = 6.0
    blur_sigma: float = 1.0
    position_jitter: int = 4
    shared_header_prob: float = 0.3


BASE_DIFFICULTY = Difficulty(
    noise_sigma=24, max_rotation_deg=6, blur_sigma=1.0, position_jitter=4, shared_header_prob=0.3
)
CALIBRATION_SCALES: tuple[float, ...] = (0.5, 0.75, 1.0, 1.25, 1.5, 2.0, 2.5)
CALIBRATION_BASES: tuple[int, ...] = (900, 901, 902)
HEADER_PROB_CAP = 0.9


def scale_difficulty(base: Difficulty, k: float) -> Difficulty:
    """Multiply every field by `k`; the header probability is capped, jitter is rounded."""
    return Difficulty(
        noise_sigma=base.noise_sigma * k,
        max_rotation_deg=base.max_rotation_deg * k,
        blur_sigma=base.blur_sigma * k,
        position_jitter=int(round(base.position_jitter * k)),
        shared_header_prob=min(HEADER_PROB_CAP, base.shared_header_prob * k),
    )


# Fixed before calibration ran (plan amendment C4); a pin test hashes this list.
CALIBRATION_CANDIDATES: tuple[Difficulty, ...] = tuple(
    scale_difficulty(BASE_DIFFICULTY, k) for k in CALIBRATION_SCALES
)

# Frozen by calibration (HOG + logistic regression only); see the plan's Execute log.
DEFAULT_DIFFICULTY = Difficulty(
    noise_sigma=60.0, max_rotation_deg=15.0, blur_sigma=2.5, position_jitter=10, shared_header_prob=0.75
)  # candidate k=2.5: min HOG+LR macro-F1 over bases 900-902 is 0.845, the closest to 0.75 in 0.60-0.90


def difficulty_fingerprint() -> str:
    """Hash of the base, the scales and the candidate list, for the pin test."""
    parts = [repr(BASE_DIFFICULTY), repr(CALIBRATION_SCALES), repr(CALIBRATION_BASES)]
    parts += [repr(d) for d in CALIBRATION_CANDIDATES]
    return hashlib.sha1("|".join(parts).encode()).hexdigest()


# ── drawing ──────────────────────────────────────────────────────────────────


class _Pen:
    """Draws onto a float canvas and records the continuous layout parameters it drew."""

    def __init__(self, size: int, rng: np.random.Generator, jitter: int, ink: float):
        self.c = np.full((size, size), 255.0)
        self.size, self.rng, self.jitter, self.ink = size, rng, jitter, ink
        self.s = size / 64.0
        self.params: list[float] = []

    def u(self, lo: float, hi: float) -> float:
        v = float(self.rng.uniform(lo, hi))
        self.params.append(v)
        return v

    def n(self, lo: int, hi: int) -> int:
        v = int(self.rng.integers(lo, hi + 1))
        self.params.append(float(v))
        return v

    def jit(self) -> int:
        return int(self.rng.integers(-self.jitter, self.jitter + 1)) if self.jitter > 0 else 0

    def fill(self, x0: float, y0: float, x1: float, y1: float, value: float | None = None) -> None:
        s, n = self.s, self.size
        xa, xb = sorted((int(round(x0 * s)), int(round(x1 * s))))
        ya, yb = sorted((int(round(y0 * s)), int(round(y1 * s))))
        xa, ya, xb, yb = max(xa, 0), max(ya, 0), min(max(xb, xa + 1), n), min(max(yb, ya + 1), n)
        if xa < n and ya < n and xb > 0 and yb > 0:
            self.c[ya:yb, xa:xb] = self.ink if value is None else value

    def outline(self, x0: float, y0: float, x1: float, y1: float) -> None:
        self.fill(x0, y0, x1, y0 + 1)
        self.fill(x0, y1, x1, y1 + 1)
        self.fill(x0, y0, x0 + 1, y1)
        self.fill(x1, y0, x1 + 1, y1 + 1)

    def text_line(self, x: float, y: float, width: float, thick: float = 1.5) -> None:
        cur, end = x, x + width
        while cur < end:
            w = float(self.rng.uniform(2.0, 6.0))
            self.fill(cur, y, min(cur + w, end), y + thick)
            cur += w + float(self.rng.uniform(1.0, 2.2))


def _header(p: _Pen) -> None:
    """A title bar several classes may share."""
    x, y = p.u(4, 12) + p.jit(), p.u(3, 6) + p.jit()
    p.fill(x, y, x + p.u(16, 34), y + p.u(3, 5))


def _invoice(p: _Pen, shared: bool) -> None:
    if not shared:
        x, y = p.u(4, 10) + p.jit(), p.u(4, 8) + p.jit()
        p.fill(x, y, x + p.u(14, 26), y + p.u(4, 7))
    top = p.u(18, 28)
    rows, sp = p.n(4, 8), p.u(3.5, 5.5)
    x0, x1 = p.u(3, 7), p.u(57, 61)
    for r in range(rows + 1):
        yy = top + r * sp + p.jit() * 0.3
        p.fill(x0, yy, x1, yy + 1)
    for _ in range(p.n(2, 3)):
        xx = p.u(14, 50) + p.jit() * 0.5
        p.fill(xx, top, xx + 1, top + rows * sp)
    for r in range(rows):
        p.text_line(x0 + 2, top + r * sp + 1.5, p.u(6, 12))
    bx, by = p.u(38, 44) + p.jit(), top + rows * sp + p.u(2, 4)
    p.outline(bx, by, bx + p.u(14, 20), by + p.u(5, 8))


def _letter(p: _Pen, shared: bool) -> None:
    ax, ay = p.u(34, 42) + p.jit(), p.u(5, 9) + p.jit()
    for r in range(3):
        p.text_line(ax, ay + r * 3, p.u(10, 20))
    top, lines, sp = p.u(20, 26), p.n(8, 12), p.u(2.8, 3.6)
    x0 = p.u(4, 8) + p.jit() * 0.5
    for r in range(lines):
        w = p.u(42, 54) if r < lines - 1 else p.u(10, 30)
        p.text_line(x0, top + r * sp + p.jit() * 0.3, w)
    sy = p.u(54, 60)
    p.fill(x0, sy, x0 + p.u(12, 20), sy + 1)


def _form(p: _Pen, shared: bool) -> None:
    rows, sp = p.n(5, 7), p.u(6, 8)
    top = p.u(8, 14) if not shared else p.u(14, 18)
    for r in range(rows):
        yy = top + r * sp + p.jit() * 0.5
        bx = p.u(4, 9) + p.jit() * 0.5
        p.outline(bx, yy, bx + 4, yy + 4)
        p.text_line(bx + 7, yy + 1, p.u(10, 20))
        fx = p.u(30, 36)
        p.outline(fx, yy - 1, fx + p.u(20, 26), yy + 4)


def _receipt(p: _Pen, shared: bool) -> None:
    cx, width = p.u(28, 36) + p.jit() * 0.5, p.u(22, 30)
    x0 = cx - width / 2
    p.fill(x0 + 3, p.u(3, 6), x0 + width - 3, p.u(8, 10))
    top, lines, sp = p.u(12, 16), p.n(8, 12), p.u(3, 4)
    for r in range(lines):
        yy = top + r * sp + p.jit() * 0.3
        p.text_line(x0 + 1, yy, p.u(8, width * 0.6))
        p.fill(x0 + width - p.u(4, 7), yy, x0 + width - 1, yy + 1.5)
    by = p.u(52, 56)
    cur = x0 + 2
    for _ in range(p.n(10, 16)):
        w = p.u(0.8, 2.2)
        p.fill(cur, by, cur + w, by + p.u(6, 9))
        cur += w + p.u(0.8, 2.0)


_DRAW = (_invoice, _letter, _form, _receipt)


def _key(params: Sequence[float]) -> str:
    return hashlib.sha1(np.round(np.asarray(params, dtype=np.float64), 2).tobytes()).hexdigest()


def make_documents(
    n: int,
    seed: int,
    size: int = 64,
    difficulty: Difficulty | None = None,
) -> tuple[np.ndarray, np.ndarray, list[str]]:
    """`(X uint8 [n, size, size], y int [n], layout_keys)`; classes balanced, one rng per call."""
    d = DEFAULT_DIFFICULTY if difficulty is None else difficulty
    rng = np.random.default_rng(seed)
    y = rng.permutation(np.arange(n) % len(CLASSES)).astype(np.int64)
    X = np.empty((n, size, size), dtype=np.uint8)
    keys: list[str] = []
    for i in range(n):
        p = _Pen(size, rng, d.position_jitter, float(rng.uniform(15, 90)))
        shared = bool(rng.random() < d.shared_header_prob)
        if shared:
            _header(p)
        _DRAW[int(y[i])](p, shared)
        img = p.c
        if d.max_rotation_deg > 0:
            angle = float(rng.uniform(-d.max_rotation_deg, d.max_rotation_deg))
            img = ndimage.rotate(img, angle, reshape=False, order=1, mode="constant", cval=255.0)
        if d.blur_sigma > 0:
            img = ndimage.gaussian_filter(img, d.blur_sigma)
        if d.noise_sigma > 0:
            img = img + rng.normal(0.0, d.noise_sigma, img.shape)
        X[i] = np.clip(np.rint(img), 0, 255).astype(np.uint8)
        keys.append(_key(p.params))
    return X, y, keys


def split_seeds(base: int) -> tuple[int, int, int]:
    """Disjoint seeds for train, validation and test."""
    return base, base + 1_000_003, base + 2_000_003


# ── split disjointness ───────────────────────────────────────────────────────


def image_hashes(X: np.ndarray) -> set[str]:
    return {hashlib.sha1(np.ascontiguousarray(a).tobytes()).hexdigest() for a in X}


def assert_splits_disjoint(
    layout_keys: Mapping[str, Sequence[str]] | None = None, **splits: np.ndarray
) -> None:
    """Raise when two splits share an image (pixel hash) or a layout key."""
    sets = {k: image_hashes(v) for k, v in splits.items()}
    names = list(sets)
    for i, a in enumerate(names):
        for b in names[i + 1 :]:
            shared = sets[a] & sets[b]
            if shared:
                raise ValueError(f"{a} and {b} share {len(shared)} images")
    if layout_keys:
        lsets = {k: set(v) for k, v in layout_keys.items()}
        lnames = list(lsets)
        for i, a in enumerate(lnames):
            for b in lnames[i + 1 :]:
                shared = lsets[a] & lsets[b]
                if shared:
                    raise ValueError(f"{a} and {b} share {len(shared)} layout keys")


# ── folder loader ────────────────────────────────────────────────────────────


def write_folder_dataset(root: str | Path, X: np.ndarray, y: np.ndarray) -> None:
    """Write `root/<class>/<i>.npy`, one array per image."""
    root = Path(root)
    for i, (img, c) in enumerate(zip(X, y, strict=True)):
        d = root / CLASSES[int(c)]
        d.mkdir(parents=True, exist_ok=True)
        np.save(d / f"{i}.npy", img)


class FolderImageDataset:
    """Class sub-folders of `.npy` arrays, loaded lazily; classes are the sorted folder names."""

    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.classes_ = sorted(p.name for p in self.root.iterdir() if p.is_dir())
        self.items_: list[tuple[Path, int]] = []
        for label, name in enumerate(self.classes_):
            files = sorted((self.root / name).glob("*.npy"), key=lambda p: int(p.stem))
            self.items_ += [(f, label) for f in files]

    def __len__(self) -> int:
        return len(self.items_)

    def __getitem__(self, i: int) -> tuple[np.ndarray, int]:
        path, label = self.items_[i]
        return np.load(path), label

    def load_all(self) -> tuple[np.ndarray, np.ndarray]:
        X = np.stack([self[i][0] for i in range(len(self))])
        y = np.asarray([lab for _, lab in self.items_], dtype=np.int64)
        return X, y


# ── augmentation (train rows only) ───────────────────────────────────────────


def augment_batch(
    X: np.ndarray, rng: np.random.Generator, max_shift: float = 2.0, max_rotation_deg: float = 3.0
) -> np.ndarray:
    """A shifted, slightly rotated copy of `X`; the input is never mutated.

    No flip: mirroring a document changes its meaning. Only the model's `fit` calls this,
    and only on its own training rows.
    """
    out = np.empty_like(X)
    for i, img in enumerate(X):
        a = img.astype(np.float64)
        angle = float(rng.uniform(-max_rotation_deg, max_rotation_deg))
        shift = rng.uniform(-max_shift, max_shift, size=2)
        a = ndimage.rotate(a, angle, reshape=False, order=1, mode="constant", cval=255.0)
        a = ndimage.shift(a, shift, order=1, mode="constant", cval=255.0)
        out[i] = np.clip(np.rint(a), 0, 255).astype(np.uint8)
    return out

