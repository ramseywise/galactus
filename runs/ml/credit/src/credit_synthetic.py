"""Seeded twin of the raw UCI frame, for tests and `--dry-run`. Toolkit-free.

Same header, dtypes and quirks as the real file (cryptic names, undocumented codes,
duplicate rows). No value is copied from it.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

N_UNIQUE = 600
N_DUPLICATES = 3


def raw_frame(seed: int) -> pd.DataFrame:
    """`N_UNIQUE` rows plus `N_DUPLICATES` copies that differ only in `ID`."""
    rng = np.random.default_rng(seed)
    n = N_UNIQUE
    label = (rng.random(n) < 0.22).astype(int)
    risk = label + rng.normal(scale=1.2, size=n)

    data: dict[str, np.ndarray] = {
        "X1": rng.integers(1, 50, n) * 10_000,
        "X2": rng.integers(1, 3, n),
        "X3": rng.choice([0, 1, 2, 3, 4, 5, 6], n),
        "X4": rng.choice([0, 1, 2, 3], n),
        "X5": rng.integers(21, 70, n),
    }
    for i in range(6, 12):
        data[f"X{i}"] = np.clip(np.round(risk + rng.normal(scale=0.8, size=n)), -2, 8).astype(int)
    for i in range(12, 24):
        data[f"X{i}"] = rng.integers(0, 100_000, n)
    data["Y"] = label

    df = pd.DataFrame(data)
    df = pd.concat([df, df.iloc[:N_DUPLICATES]], ignore_index=True)
    df.insert(0, "ID", np.arange(1, len(df) + 1))
    return df
