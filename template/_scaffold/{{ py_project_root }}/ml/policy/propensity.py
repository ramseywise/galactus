"""Estimated propensities: the logged policy's own action shares, per context cell.

The log records the action but not the probability of choosing it, so the probability is
estimated as the empirical share of each action within a context, on a training window
that is disjoint from the evaluation rows (`assert_fit_disjoint`). Nothing here can see a
logger input that is not a column; the estimate is conditional on the recorded columns.

Prior art for the reasoning (calibrated propensity plus logged outcomes make a bandit
tractable): the reserved `bandit` entry in `ml/selection/registry.py`.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np
import pandas as pd


class PropensityTable:
    """Empirical action share per context cell, with the training count of each cell."""

    def __init__(
        self,
        keys: tuple[str, ...],
        action: str,
        cells: pd.DataFrame,
        contexts: pd.DataFrame,
    ) -> None:
        self.keys = keys
        self.action = action
        self.context_keys = tuple(k for k in keys if k != action)
        self.cells = cells.reset_index(drop=True)  # keys + count + propensity
        self.cells["_code"] = np.arange(len(self.cells))
        self._contexts = contexts  # context keys of every seen context

    @classmethod
    def fit(
        cls,
        train: pd.DataFrame,
        keys: tuple[str, ...] = ("state", "hour"),
        action: str = "hour",
        weights: Sequence[float] | None = None,
    ) -> PropensityTable:
        if action not in keys:
            raise ValueError(f"action column {action!r} must be one of the keys {keys}")
        ctx = [k for k in keys if k != action]
        df = train[list(keys)].copy()
        df["_w"] = 1.0 if weights is None else np.asarray(weights, dtype=float)
        df = df[df["_w"] > 0]
        cells = (
            df.groupby(list(keys), dropna=True, sort=True, observed=True)["_w"]
            .sum()
            .rename("count")
            .reset_index()
        )
        if ctx:
            total = cells.groupby(ctx, observed=True)["count"].transform("sum")
        else:
            total = cells["count"].sum()
        cells["propensity"] = cells["count"] / total
        contexts = (
            cells[ctx].drop_duplicates().reset_index(drop=True) if ctx else pd.DataFrame(index=[0])
        )
        return cls(tuple(keys), action, cells, contexts)

    def lookup(
        self, frame: pd.DataFrame, actions: Sequence[Any] | None = None
    ) -> tuple[np.ndarray, np.ndarray]:
        """Propensity and training count per row (NaN where the cell was never logged).

        `actions` defaults to the logged action column of `frame`; pass a policy's actions
        to ask how likely the logger was to have chosen what the policy would.
        """
        q = frame[list(self.context_keys)].reset_index(drop=True).copy()
        q[self.action] = frame[self.action].to_numpy() if actions is None else np.asarray(actions)
        merged = q.merge(self.cells, how="left", on=list(self.keys), sort=False)
        return merged["propensity"].to_numpy(dtype=float), merged["count"].to_numpy(dtype=float)

    def cell_codes(self, frame: pd.DataFrame, actions: Sequence[Any] | None = None) -> np.ndarray:
        """Row index of each row's (context, action) cell in `cells`, -1 where it is absent."""
        q = frame[list(self.context_keys)].reset_index(drop=True).copy()
        q[self.action] = frame[self.action].to_numpy() if actions is None else np.asarray(actions)
        merged = q.merge(
            self.cells[[*self.keys, "_code"]], how="left", on=list(self.keys), sort=False
        )
        return merged["_code"].fillna(-1).to_numpy(dtype=int)

    def context_of_cell(self) -> np.ndarray:
        """Context id of every cell, so cell counts can be summed to context totals."""
        if not self.context_keys:
            return np.zeros(len(self.cells), dtype=int)
        return (
            self.cells.groupby(list(self.context_keys), observed=True, sort=False)
            .ngroup()
            .to_numpy()
        )

    def has_context(self, frame: pd.DataFrame) -> np.ndarray:
        """True where the row's context (every key but the action) was seen in training."""
        if not self.context_keys:
            return np.ones(len(frame), dtype=bool)
        q = frame[list(self.context_keys)].reset_index(drop=True)
        flag = self._contexts.assign(_seen=True)
        merged = q.merge(flag, how="left", on=list(self.context_keys), sort=False)
        return merged["_seen"].fillna(False).to_numpy(dtype=bool)


@dataclass(frozen=True)
class ColumnGap:
    """How much the action share moves with one extra column inside the table's cells."""

    column: str
    checked: bool
    reason: str  # why it was not checked, "" when checked
    n_cells: int
    max_abs: float  # largest absolute difference in action share between levels
    max_rel: float  # largest spread between levels' shares, relative to the pooled share
    add_key: bool


def conditional_gap(
    train: pd.DataFrame,
    keys: tuple[str, ...],
    extra_col: str,
    action: str = "hour",
    min_rows: int = 30,
    rel_threshold: float = 0.10,
) -> ColumnGap:
    """Does the logger's action share vary with `extra_col` inside each (context, action) cell?

    Within each context cell, the action shares are computed per level of `extra_col`
    (levels with at least `min_rows` rows). The implied relative weight error of ignoring
    the column is the spread between the levels' shares over the pooled share `p`
    (the weights of two levels differ by that fraction when one pooled weight serves
    both: conservative, larger than the error against either level alone). The column
    needs adding to the keys when that exceeds `rel_threshold` in any cell. There is no
    absolute floor: a small gap on a small share is a large weight error.
    """
    if extra_col not in train.columns:
        return ColumnGap(extra_col, False, "column not in the frame", 0, 0.0, 0.0, False)
    ctx = [k for k in keys if k != action]
    group = [*ctx, extra_col]
    level_n = train.groupby(group, observed=True, dropna=True).size().rename("n").reset_index()
    level_n = level_n[level_n["n"] >= min_rows]
    if level_n.empty:
        return ColumnGap(
            extra_col,
            False,
            f"no context cell has a level with {min_rows} or more rows",
            0,
            0.0,
            0.0,
            False,
        )
    level_act = (
        train.groupby([*group, action], observed=True, dropna=True).size().rename("k").reset_index()
    )
    level = level_act.merge(level_n, on=group, how="inner")
    level["q"] = level["k"] / level["n"]
    if ctx:
        pooled = train.groupby([*ctx, action], observed=True).size().rename("kp").reset_index()
        tot = train.groupby(ctx, observed=True).size().rename("np").reset_index()
        pooled = pooled.merge(tot, on=ctx)
    else:
        pooled = train.groupby([action]).size().rename("kp").reset_index()
        pooled["np"] = len(train)
    pooled["p"] = pooled["kp"] / pooled["np"]
    level = level.merge(pooled[[*ctx, action, "p"]], on=[*ctx, action], how="left")
    # a level that never chose an action has share 0 for it: add those rows so a level that
    # avoids an action the pool uses is seen (otherwise only chosen actions are compared).
    full = (
        level_n.merge(pooled[[*ctx, action, "p"]], on=ctx, how="left")
        if ctx
        else level_n.merge(pooled[[action, "p"]], how="cross")
    )
    full = full.merge(
        level[[*ctx, extra_col, action, "q"]], on=[*ctx, extra_col, action], how="left"
    )
    full["q"] = full["q"].fillna(0.0)
    cell_keys = [*ctx, action]
    agg = full.groupby(cell_keys, observed=True).agg(
        hi=("q", "max"), lo=("q", "min"), p=("p", "first")
    )
    spread = agg["hi"] - agg["lo"]
    max_abs = float(spread.max()) if len(spread) else 0.0
    max_rel = float((spread / agg["p"]).max()) if len(spread) else 0.0
    return ColumnGap(
        extra_col, True, "", len(level_n), max_abs, max_rel, bool(max_rel > rel_threshold)
    )


def select_extra_keys(
    train: pd.DataFrame,
    keys: tuple[str, ...],
    candidates: Sequence[str],
    action: str = "hour",
    min_rows: int = 30,
    rel_threshold: float = 0.10,
) -> tuple[tuple[str, ...], list[ColumnGap]]:
    """Run `conditional_gap` on every candidate column and return the keys to add, plus every gap.

    Every candidate gets an entry, checked or not, so the report can list each recorded
    column by name with its largest relative error or the reason it was not checked. Each
    column is checked one at a time: interactions among them are not checked.
    """
    gaps = [conditional_gap(train, keys, c, action, min_rows, rel_threshold) for c in candidates]
    return tuple(g.column for g in gaps if g.add_key), gaps
