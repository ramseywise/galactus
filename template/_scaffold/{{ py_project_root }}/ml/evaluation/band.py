"""Automate, review or reject: two thresholds chosen from stated costs, out of fold.

One threshold gives a flag or not. A review band adds the third answer, "a person
should look", and prices it: a case sent to review costs `review_cost`, a case
automated as negative costs `cost_fn` if it was positive, and a case rejected
(flagged positive) costs `cost_fp` if it was negative.

    cost(lo, hi) = cost_fn * (positives scored below lo)
                 + review_cost * (rows scored in [lo, hi))
                 + cost_fp * (negatives scored at or above hi)

Scores below `automate_threshold` (lo) are automated as negative; scores at or above
`reject_threshold` (hi) are rejected, flagged as positive; the rest go to review. The
band is empty when lo == hi.

Two stipulations the reader must carry with every figure from here:

- The review is assumed to be decided correctly: a reviewed case costs `review_cost`
  and carries no residual error (`reviewer_assumption`). A real reviewer errs.
- With calibrated scores and that reviewer the optimum has a closed form,
  `lo = review_cost / cost_fn`, `hi = 1 - review_cost / cost_fp`. It is **not** used
  to choose the pair, because real scores are rarely calibrated; the pair is chosen
  from the data. The formula serves as a test oracle only.

Honesty about what is measured: for each fold the pair is chosen on the *other* folds
and costed on its own, and every cost and volume reported is pooled over those
held-out evaluations. The one deployable pair is chosen over all rows and no cost is
claimed for it beyond `selection_cost`, its cost on the rows that chose it.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np

from ml.evaluation.threshold import _validated_test_folds

DEFAULT_SWEEP_COSTS = (0.0, 0.1, 0.25, 0.5, 0.75, 1.0, 1.5)
REVIEWER_ASSUMPTION = "every reviewed case is decided correctly"


@dataclass(frozen=True)
class BandStats:
    name: str  # automate | review | reject
    n: int
    share: float
    n_positive: int
    cost: float


@dataclass(frozen=True)
class ReviewCostPoint:
    review_cost: float
    automate_threshold: float
    reject_threshold: float
    review_share: float
    total_cost: float
    """Pooled held-out cost, pairs re-selected out of fold at this review cost."""
    selection_cost: float
    """The all-rows pair's cost on all rows (the rows that chose it)."""


@dataclass(frozen=True)
class DecisionBand:
    automate_threshold: float
    reject_threshold: float
    fold_pairs: tuple[tuple[float, float], ...]
    bands: tuple[BandStats, ...]
    total_cost: float
    single_threshold_cost: float
    n_candidates: int
    review_cost: float
    cost_fp: float
    cost_fn: float
    cost_basis: str
    sweep: tuple[ReviewCostPoint, ...]
    selection_cost: float = 0.0
    unstable: bool = False
    empty_by_cost: bool = False
    pair_selected_on: str = "all rows"
    costs_measured_on: str = "held-out folds"
    reviewer_assumption: str = REVIEWER_ASSUMPTION

    @property
    def caveat(self) -> str | None:
        if self.cost_basis != "stipulated":
            return None
        return (
            f"Stipulated, not measured: the review cost ({self.review_cost:g}) and the error "
            f"costs (false positive {self.cost_fp:g}, false negative {self.cost_fn:g}) are "
            f"assumptions, and the review is assumed correct: {self.reviewer_assumption}. "
            "Any comparison with a single threshold rests on both."
        )


def _candidates(scores: np.ndarray, max_candidates: int) -> np.ndarray:
    unique = np.unique(scores)
    if len(unique) <= max_candidates:
        return unique
    picked = np.quantile(scores, np.linspace(0.0, 1.0, max_candidates), method="nearest")
    return np.unique(picked)


def _above(x: float) -> float:
    return float(np.nextafter(x, np.inf))


def _search(scores, actual, *, cost_fp, cost_fn, review_cost, max_candidates, diagonal_only):
    """Best (lo, hi) on these rows by exhaustive grid; returns pair, cost, runner-up cost."""
    cand = _candidates(scores, max_candidates)
    grid = np.append(cand, _above(float(cand[-1])))  # a value above every score: reject nothing
    order = np.argsort(scores, kind="stable")
    s_sorted = scores[order]
    pos_cum = np.concatenate(([0], np.cumsum(actual[order])))
    below = np.searchsorted(s_sorted, grid, side="left")  # rows with score < g
    pos_below = pos_cum[below]
    n_neg = len(scores) - int(actual.sum())
    neg_below = below - pos_below
    # cost[i, j]: lo = grid[i], hi = grid[j], i <= j
    cost = (
        cost_fn * pos_below[:, None]
        + review_cost * (below[None, :] - below[:, None])
        + cost_fp * (n_neg - neg_below)[None, :]
    ).astype(float)
    review_rows = below[None, :] - below[:, None]
    m = len(grid)
    ii, jj = np.indices((m, m))
    valid = (ii == jj) if diagonal_only else (jj >= ii)
    cost = np.where(valid, cost, np.inf)
    key_cost = np.round(cost, 9).ravel()
    key_rev = np.where(valid, review_rows, np.iinfo(np.int64).max).ravel()
    best = int(np.lexsort((ii.ravel(), key_rev, key_cost))[0])
    bi, bj = divmod(best, m)
    # Runner-up: best pair that is not a near neighbour of the chosen one on the grid.
    gap_cells = max(1, m // 20)
    far = valid & ((np.abs(ii - bi) > gap_cells) | (np.abs(jj - bj) > gap_cells))
    runner = float(np.min(np.where(far, cost, np.inf)))
    return (
        (float(grid[bi]), float(grid[bj])),
        float(cost[bi, bj]),
        runner,
        len(cand),
    )


def _counts(scores, actual, lo, hi):
    auto = scores < lo
    rej = scores >= hi
    rev = ~auto & ~rej
    return [(int(m.sum()), int((m & (actual == 1)).sum())) for m in (auto, rev, rej)]


def _cost_of(counts, *, cost_fp, cost_fn, review_cost) -> float:
    (_, pos_auto), (n_rev, _), (n_rej, pos_rej) = counts
    return float(cost_fn * pos_auto + review_cost * n_rev + cost_fp * (n_rej - pos_rej))


def _held_out(
    scores,
    actual,
    test_folds,
    covered,
    *,
    cost_fp,
    cost_fn,
    review_cost,
    max_candidates,
    diagonal_only,
):
    """Per-fold pairs chosen on the other folds; pooled counts on the held-out rows."""
    pooled = np.zeros((3, 2), dtype=np.int64)
    pairs = []
    for test_idx in test_folds:
        sel = np.setdiff1d(covered, test_idx)
        (lo, hi), _, _, _ = _search(
            scores[sel],
            actual[sel],
            cost_fp=cost_fp,
            cost_fn=cost_fn,
            review_cost=review_cost,
            max_candidates=max_candidates,
            diagonal_only=diagonal_only,
        )
        pairs.append((lo, hi))
        pooled += np.array(_counts(scores[test_idx], actual[test_idx], lo, hi), dtype=np.int64)
    counts = [(int(n), int(p)) for n, p in pooled]
    return pairs, counts


def choose_band(
    y_true,
    y_prob,
    folds,
    *,
    cost_fp: float,
    cost_fn: float,
    review_cost: float,
    positive_label: Any = 1,
    cost_basis: str = "stipulated",
    sweep_costs=DEFAULT_SWEEP_COSTS,
    max_candidates: int = 200,
) -> DecisionBand:
    """Choose the automate and reject thresholds out of fold and cost each band.

    `folds` is the same `(train_idx, test_idx)` list handed to `cross_val_predict`; only
    the test indices are used and they must partition the rows. `cost_basis` is
    `"stipulated"` when the costs are assumed rather than measured; the result then
    carries a caveat that every report must print. A review cost at or above
    `cost_fn * cost_fp / (cost_fn + cost_fp)` can never pay for itself, so the band is
    empty (`lo == hi`) and `empty_by_cost` is set; this is reported, not raised.
    """
    if review_cost < 0:
        raise ValueError(f"review_cost must be non-negative, got {review_cost}")
    if max_candidates < 2:
        raise ValueError(f"max_candidates must be at least 2, got {max_candidates}")
    y_true, y_prob, test_folds, covered = _validated_test_folds(
        y_true, y_prob, folds, cost_fp=cost_fp, cost_fn=cost_fn
    )
    actual = (y_true == positive_label).astype(np.int64)
    scores = y_prob
    total_rows = len(scores)
    ceiling = cost_fn * cost_fp / (cost_fn + cost_fp)

    def run(rc: float):
        diag = rc >= ceiling
        kw = {
            "cost_fp": cost_fp,
            "cost_fn": cost_fn,
            "review_cost": rc,
            "max_candidates": max_candidates,
        }
        pairs, counts = _held_out(scores, actual, test_folds, covered, diagonal_only=diag, **kw)
        pair, sel_cost, runner, n_cand = _search(scores, actual, diagonal_only=diag, **kw)
        return diag, pairs, counts, pair, sel_cost, runner, n_cand

    diag, pairs, counts, pair, sel_cost, runner, n_cand = run(review_cost)
    lo, hi = pair
    names = ("automate", "review", "reject")
    unit = {"cost_fp": cost_fp, "cost_fn": cost_fn, "review_cost": review_cost}
    band_costs = (
        float(cost_fn * counts[0][1]),
        float(review_cost * counts[1][0]),
        float(cost_fp * (counts[2][0] - counts[2][1])),
    )
    bands = tuple(
        BandStats(name=nm, n=n, share=n / total_rows, n_positive=p, cost=c)
        for nm, (n, p), c in zip(names, counts, band_costs, strict=True)
    )
    total_cost = _cost_of(counts, **unit)

    _, single_counts = _held_out(
        scores,
        actual,
        test_folds,
        covered,
        cost_fp=cost_fp,
        cost_fn=cost_fn,
        review_cost=review_cost,
        max_candidates=max_candidates,
        diagonal_only=True,
    )
    single_cost = _cost_of(single_counts, **unit)

    # Unstable: the standard error of the deployable pair's per-row cost over the folds
    # exceeds the per-row gap to the best clearly different pair.
    fold_costs = np.array(
        [_cost_of(_counts(scores[t], actual[t], lo, hi), **unit) / len(t) for t in test_folds]
    )
    spread = float(fold_costs.std(ddof=1) / np.sqrt(len(fold_costs)))
    gap = (runner - sel_cost) / total_rows if np.isfinite(runner) else np.inf
    unstable = bool(spread > gap)

    points = []
    for rc in sweep_costs:
        if rc < 0:
            raise ValueError(f"sweep review costs must be non-negative, got {rc}")
        _, _, c, (plo, phi), scost, _, _ = run(rc)
        points.append(
            ReviewCostPoint(
                review_cost=float(rc),
                automate_threshold=plo,
                reject_threshold=phi,
                review_share=c[1][0] / total_rows,
                total_cost=_cost_of(c, cost_fp=cost_fp, cost_fn=cost_fn, review_cost=rc),
                selection_cost=scost,
            )
        )

    return DecisionBand(
        automate_threshold=lo,
        reject_threshold=hi,
        fold_pairs=tuple(pairs),
        bands=bands,
        total_cost=total_cost,
        single_threshold_cost=single_cost,
        n_candidates=n_cand,
        review_cost=float(review_cost),
        cost_fp=float(cost_fp),
        cost_fn=float(cost_fn),
        cost_basis=cost_basis,
        sweep=tuple(points),
        selection_cost=sel_cost,
        unstable=unstable,
        empty_by_cost=bool(diag),
    )
