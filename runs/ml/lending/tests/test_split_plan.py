"""Guard (c): `build_split_plan` must refuse folds that share a group (TE-001)."""

from __future__ import annotations

from types import SimpleNamespace as Ns

import numpy as np
import pandas as pd
import pytest

pytest.importorskip("ml.evaluation.splitting")

from ml.evaluation.splitting import GroupLeakageError

import splits
from frame import GROUP_COL, TARGET


def _frame() -> pd.DataFrame:
    # Every group holds two adjacent rows.
    return pd.DataFrame(
        {
            GROUP_COL: [f"g{i // 2}" for i in range(40)],
            TARGET: [(i // 2) % 2 for i in range(40)],
            "x": range(40),
        }
    )


def _splitter_yielding(folds):
    return lambda **_: Ns(
        splitter=Ns(split=lambda *a, **k: iter(folds)), kind="stub", reason="stub."
    )


def test_fold_sharing_a_group_aborts(monkeypatch):
    # Row 0 and row 1 are one borrower, on opposite sides of the fold.
    folds = [(np.arange(1, 40), np.array([0]))]
    monkeypatch.setattr(splits, "make_splitter", _splitter_yielding(folds))
    with pytest.raises(GroupLeakageError):
        splits.build_split_plan(_frame(), n_splits=1)


def test_real_splitter_passes_and_keeps_groups_whole():
    df = _frame()
    plan = splits.build_split_plan(df, n_splits=4)
    assert plan.n_splits == 4
    for train, test in plan.splitter.split():
        assert not set(df[GROUP_COL].iloc[train]) & set(df[GROUP_COL].iloc[test])
