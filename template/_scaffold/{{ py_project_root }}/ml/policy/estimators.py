"""Off-policy value of a deterministic policy from a logged decision log.

`estimate_value` returns clipped inverse-propensity (IPS), self-normalised (SNIPS) or
doubly robust (DR) value with a user-clustered interval, the effective sample size, the
largest weight and the clip share, or `NotApplicable(reason)`. It never returns a number
for a policy the log cannot support: support is checked first, on every acting context
(`support.check_support`), and "no matching rows" is not zero.

Definitions (all computed here, never by the model):

- weight `w = 1[policy action == logged action] / propensity`, clipped at `w_max`;
- `MIN_PROP = 1 / w_max`, so at any clip level no supported weight is clipped
  (`clip_share` is 0 for a supported result; a non-zero value raises, unless the caller
  lowers `min_prop` explicitly, in which case the result is marked unreliable);
- ESS = (sum w)^2 / sum w^2 over matching rows, on the clipped weights;
- reliable when ESS >= max(100, 1% of acted rows) and clip_share <= `MAX_CLIP_SHARE`.

Abstained contexts (`ABSTAIN`) are excluded from the estimate, not scored as zero.
DR is exploratory: `reliable` does not check the reward model's fit.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from .bootstrap import interval_with_failures, user_counts
from .propensity import PropensityTable
from .support import ABSTAIN, MIN_COUNT, W_MAX, PropensitySource, assert_fit_disjoint, check_support

MAX_CLIP_SHARE: float = 0.01
ESS_FLOOR_ABS: int = 100
ESS_FLOOR_SHARE: float = 0.01
METHODS = ("ips", "snips", "dr")

OutcomeModel = Callable[[pd.DataFrame, np.ndarray], np.ndarray]


class ClipInvariantError(AssertionError):
    """A supported result had clipped weights: `MIN_PROP = 1 / w_max` should make that impossible."""


@dataclass(frozen=True)
class NotApplicable:
    """The estimator declines. A first-class result with a reason, not an error and not zero."""

    reason: str


@dataclass(frozen=True)
class ValueResult:
    value: float
    ci_low: float
    ci_high: float
    ess: float
    max_weight: float
    clip_share: float
    reliable: bool
    method: str
    w_max: float
    n_rows: int
    n_acted: int
    acted_share: float
    n_matching: int
    n_boot: int
    n_failed: int
    n_users: int
    seed: int
    boot_values: np.ndarray = field(repr=False, compare=False, default_factory=lambda: np.empty(0))

    def line(self) -> str:
        """The value line: the number never travels without its ESS, max weight and clip level."""
        return (
            f"{self.method} value {self.value:.4f} [{self.ci_low:.4f}, {self.ci_high:.4f}] "
            f"ESS {self.ess:.1f} (clipped weights) max weight {self.max_weight:.2f} "
            f"w_max {self.w_max:g} clip share {self.clip_share:.4f} "
            f"acted {self.n_acted}/{self.n_rows} ({self.acted_share:.2%}) "
            f"replicates {self.n_boot} run, {self.n_failed} failed "
            f"{'reliable' if self.reliable else 'UNRELIABLE'}"
        )


@dataclass(frozen=True)
class PairedResult:
    diff: float
    ci_low: float
    ci_high: float
    n_boot: int
    n_failed: int
    n_acted: int
    reliable: bool
    better: bool  # lower bound above zero and both results reliable


def _combine(method: str, wr: float, w: float, n: float, dm: float, corr: float) -> float:
    if n <= 0:
        return float("nan")
    if method == "ips":
        return wr / n
    if method == "snips":
        return wr / w if w > 0 else float("nan")
    return (dm + corr) / n


def estimate_value(
    frame: pd.DataFrame,
    policy_actions: Sequence[int],
    propensity: PropensitySource,
    *,
    reward: str = "picked_up",
    user: str = "user_id",
    action: str = "hour",
    method: str = "snips",
    w_max: float = W_MAX,
    outcome_model: OutcomeModel | None = None,
    n_boot: int = 1000,
    seed: int = 0,
    train: pd.DataFrame | None = None,
    min_count: int = MIN_COUNT,
    min_prop: float | None = None,
    context_cols: Sequence[str] = (),
    max_seconds: float = 600.0,
    fit_frame: pd.DataFrame | None = None,
) -> ValueResult | NotApplicable:
    """Off-policy value of `policy_actions` over `frame`, or `NotApplicable(reason)`.

    Disjointness of the rows that fit the propensity table from `frame` is the caller's
    to guarantee. Pass the fitting rows as `fit_frame` to have it checked here (by index
    label; `PropensityLeakError` on any shared row). Without it nothing is checked.

    With `train` (and a `PropensityTable`), every bootstrap replicate resamples users in
    `train` and `frame` together and refits the table, so the interval carries propensity-
    fit error. Without it the propensity source is held fixed (known propensities).
    """
    if method not in METHODS:
        raise ValueError(f"method must be one of {METHODS}, got {method!r}")
    if method == "dr" and outcome_model is None:
        raise ValueError("method 'dr' needs a outcome_model")
    if train is not None and not isinstance(propensity, PropensityTable):
        raise ValueError("refitting per replicate (train=...) needs a PropensityTable")
    if fit_frame is not None:
        assert_fit_disjoint(fit_frame.index, frame.index)
    explicit_min_prop = min_prop is not None
    mp = 1.0 / w_max if min_prop is None else float(min_prop)

    sup = check_support(propensity, frame, policy_actions, mp, min_count, context_cols)
    if not sup.ok:
        return NotApplicable(sup.reason)

    df = frame.reset_index(drop=True)
    pol = np.asarray(policy_actions).astype(int)
    logged = df[action].to_numpy()
    acting = pol != ABSTAIN
    match = acting & (pol == logged)
    n_rows, n_acted, n_match = len(df), int(acting.sum()), int(match.sum())
    prop_log, _ = propensity.lookup(df, logged)
    if n_match == 0 or not np.isfinite(prop_log[match]).all() or (prop_log[match] <= 0).any():
        return NotApplicable("no matching rows: the policy and the log never agree")

    r = df[reward].to_numpy(dtype=float)
    raw_w = np.zeros(n_rows)
    raw_w[match] = 1.0 / prop_log[match]
    w = np.minimum(raw_w, w_max)
    clipped = match & (raw_w > w_max * (1 + 1e-9))
    clip_share = float(clipped.sum() / n_match)
    if clip_share > 0 and not explicit_min_prop:
        raise ClipInvariantError(
            f"clip share {clip_share:.4f} > 0 on a supported result: MIN_PROP should be 1 / w_max"
        )
    if w[match].sum() <= 0:
        return NotApplicable("no matching rows: weights sum to zero")

    dm = np.zeros(n_rows)
    corr_term = np.zeros(n_rows)
    if method == "dr":
        q_pol = np.asarray(outcome_model(df, np.where(acting, pol, logged)), dtype=float)
        q_log = np.asarray(outcome_model(df, logged), dtype=float)
        dm = np.where(acting, q_pol, 0.0)
        corr_term = np.where(match, r - q_log, 0.0)
    wr_terms = w * r
    value = _combine(
        method,
        float(wr_terms.sum()),
        float(w.sum()),
        float(n_acted),
        float(dm.sum()),
        float((w * corr_term).sum()),
    )
    wm = w[match]
    ess = float(wm.sum() ** 2 / (wm**2).sum())
    max_w = float(wm.max())
    reliable = bool(
        ess >= max(ESS_FLOOR_ABS, ESS_FLOOR_SHARE * n_acted) and clip_share <= MAX_CLIP_SHARE
    )

    # --- bootstrap over users --------------------------------------------------------
    users_eval = df[user].to_numpy()
    if train is not None:
        universe = pd.Index(pd.unique(np.concatenate([train[user].to_numpy(), users_eval])))
    else:
        universe = pd.Index(pd.unique(users_eval))
    n_users = len(universe)
    ucode_eval = universe.get_indexer(users_eval)
    if train is not None:
        table: PropensityTable = propensity  # type: ignore[assignment]
        ucode_train = universe.get_indexer(train[user].to_numpy())
        train_cell = table.cell_codes(train)
        keep_train = train_cell >= 0
        train_cell, ucode_train = train_cell[keep_train], ucode_train[keep_train]
        n_cells = len(table.cells)
        ctx_of_cell = table.context_of_cell()
        n_ctx = int(ctx_of_cell.max()) + 1 if n_cells else 0
        pol_cell = table.cell_codes(df, np.where(acting, pol, logged))
        used = np.unique(pol_cell[acting])
        log_cell = pol_cell  # matching rows: policy action == logged action

    def replicate(c: np.ndarray) -> float:
        cw = c[ucode_eval]
        if train is None:
            ww = w
        else:
            cell_n = np.bincount(train_cell, weights=c[ucode_train], minlength=n_cells)
            ctx_n = np.bincount(ctx_of_cell, weights=cell_n, minlength=n_ctx)
            with np.errstate(divide="ignore", invalid="ignore"):
                prop_c = cell_n / ctx_n[ctx_of_cell]
            if (cell_n[used] < min_count).any() or (prop_c[used] < mp - 1e-12).any():
                return float("nan")  # lost support: a failed replicate
            ww = np.zeros(n_rows)
            ww[match] = np.minimum(1.0 / prop_c[log_cell[match]], w_max)
        n_a = float((cw * acting).sum())
        return _combine(
            method,
            float((cw * ww * r).sum()),
            float((cw * ww).sum()),
            n_a,
            float((cw * dm).sum()),
            float((cw * ww * corr_term).sum()),
        )

    rng = np.random.default_rng(seed)
    t0 = time.perf_counter()
    first = replicate(user_counts(rng, n_users))
    per_rep = max(time.perf_counter() - t0, 1e-9)
    n_run = n_boot if per_rep * n_boot <= max_seconds else min(n_boot, 200)
    vals = np.empty(n_run)
    vals[0] = first
    for i in range(1, n_run):
        vals[i] = replicate(user_counts(rng, n_users))
    lo, hi, n_failed = interval_with_failures(vals)
    if not (np.isfinite(lo) and np.isfinite(hi)):
        return NotApplicable(
            f"interval unstable (support lost in {n_failed} of {n_run} replicates)"
        )
    return ValueResult(
        value=float(value),
        ci_low=lo,
        ci_high=hi,
        ess=ess,
        max_weight=max_w,
        clip_share=clip_share,
        reliable=reliable,
        method=method,
        w_max=float(w_max),
        n_rows=n_rows,
        n_acted=n_acted,
        acted_share=n_acted / n_rows,
        n_matching=n_match,
        n_boot=n_run,
        n_failed=n_failed,
        n_users=n_users,
        seed=seed,
        boot_values=vals,
    )


def paired_difference(a: ValueResult, b: ValueResult) -> PairedResult | NotApplicable:
    """Interval of `a - b` on the same resamples of the same users (same seed, same frame).

    Both results must come from one call pattern: same seed, replicate count, user set and
    acted rows (run `estimate_value` for both on the contexts where both policies act).
    A replicate that failed for either side is a failed replicate of the difference.
    """
    if (a.seed, a.n_boot, a.n_users, a.n_acted) != (b.seed, b.n_boot, b.n_users, b.n_acted):
        return NotApplicable(
            "results do not share resamples: seed, replicate count, users or acted rows differ"
        )
    diff_boot = a.boot_values - b.boot_values  # NaN propagates: a failure on either side fails
    lo, hi, n_failed = interval_with_failures(diff_boot)
    if not (np.isfinite(lo) and np.isfinite(hi)):
        return NotApplicable(
            f"interval unstable (support lost in {n_failed} of {a.n_boot} replicates)"
        )
    reliable = a.reliable and b.reliable
    return PairedResult(
        diff=a.value - b.value,
        ci_low=lo,
        ci_high=hi,
        n_boot=a.n_boot,
        n_failed=n_failed,
        n_acted=a.n_acted,
        reliable=reliable,
        better=bool(lo > 0 and reliable),
    )


def verdict(
    paired: PairedResult | NotApplicable, scoreable_share: float = 1.0, min_scoreable: float = 0.20
) -> str:
    """'better' only when the paired lower bound is above zero and both results are reliable."""
    if scoreable_share < min_scoreable:
        return "no evidence: support too thin"
    if isinstance(paired, NotApplicable):
        return f"no evidence: {paired.reason}"
    if paired.better:
        return "better"
    if not paired.reliable:
        return "no evidence: unreliable result"
    return "no evidence"
