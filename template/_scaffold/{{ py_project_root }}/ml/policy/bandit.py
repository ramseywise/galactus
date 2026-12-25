"""Offline bandit policies over context buckets: epsilon-greedy and Thompson (Beta-Bernoulli).

Each (bucket, action) cell keeps successes and failures from a training log. The prior of
a cell is the bucket's pooled success rate with strength `prior_strength`, so a thin cell
shrinks toward its bucket's mean instead of winning on a lucky streak. A cell is eligible
only when it has at least `min_count` training rows (and, when given, is in `allowed`,
the support set from the propensity table): the deployed policy picks only from supported,
well-sampled cells, so it is scoreable by construction. A bucket with no eligible cell, or
one never seen in training, gets `ABSTAIN`, not a guess (contract 5).

`act` is the deployed policy: the greedy action by posterior mean, deterministic.
Thompson draws (`sample_actions`) exist for seeded simulation of an online loop and are
not what the deployed policy uses. Offline only: no online learning loop ships here.

A policy built from an external list of hours is not a policy of this kind; it is scored
only if every hour it picks has logged support (`check_support` says so).
"""

from __future__ import annotations

from collections.abc import Sequence

import numpy as np
import pandas as pd

from .support import ABSTAIN, MIN_COUNT


class _BetaBucketPolicy:
    def __init__(
        self,
        bucket_cols: Sequence[str],
        action: str = "hour",
        reward: str = "picked_up",
        min_count: int = MIN_COUNT,
        prior_strength: float = 30.0,
        seed: int = 0,
    ) -> None:
        self.bucket_cols = tuple(bucket_cols)
        self.action = action
        self.reward = reward
        self.min_count = int(min_count)
        self.prior_strength = float(prior_strength)
        self.seed = seed
        # bucket -> {action: [successes, failures]}, bucket -> pooled rate
        self._cells: dict[tuple, dict[int, list[float]]] = {}
        self._pooled: dict[tuple, float] = {}
        self._allowed: dict[tuple, set[int]] | None = None

    # -- fitting ----------------------------------------------------------------------
    def fit(self, train: pd.DataFrame, allowed: pd.DataFrame | None = None):
        """Fit on `train`. `allowed` (bucket cols + action) narrows the eligible cells."""
        y = train[self.reward].to_numpy(dtype=float)
        if not np.isin(y, (0.0, 1.0)).all():
            raise ValueError("Beta-Bernoulli policy needs a 0/1 reward")
        self._cells, self._pooled = {}, {}
        keys = train[list(self.bucket_cols)].itertuples(index=False, name=None)
        acts = train[self.action].to_numpy()
        for key, a, r in zip(keys, acts, y, strict=False):
            cell = self._cells.setdefault(key, {}).setdefault(int(a), [0.0, 0.0])
            cell[0 if r == 1.0 else 1] += 1.0
        for key, cells in self._cells.items():
            s = sum(c[0] for c in cells.values())
            n = sum(c[0] + c[1] for c in cells.values())
            self._pooled[key] = s / n
        self._allowed = None
        if allowed is not None:
            self._allowed = {}
            for row in allowed[[*self.bucket_cols, self.action]].itertuples(index=False, name=None):
                self._allowed.setdefault(tuple(row[:-1]), set()).add(int(row[-1]))
        return self

    def observe(self, bucket: tuple, action: int, reward: float) -> None:
        """Add one outcome (used by the seeded online simulation, not by the deployed policy)."""
        cells = self._cells.setdefault(bucket, {})
        cell = cells.setdefault(int(action), [0.0, 0.0])
        cell[0 if reward == 1.0 else 1] += 1.0
        n = sum(c[0] + c[1] for c in cells.values())
        self._pooled[bucket] = sum(c[0] for c in cells.values()) / n

    # -- state ------------------------------------------------------------------------
    def eligible(self, bucket: tuple) -> list[int]:
        cells = self._cells.get(bucket)
        if not cells:
            return []
        acts = [a for a, (s, f) in cells.items() if s + f >= self.min_count]
        if self._allowed is not None:
            acts = [a for a in acts if a in self._allowed.get(bucket, ())]
        return sorted(acts)

    def _alpha_beta(self, bucket: tuple, action: int) -> tuple[float, float]:
        s, f = self._cells[bucket][action]
        # Laplace-smoothed pooled rate, so an all-zero or all-one bucket keeps a proper Beta prior
        cells = self._cells[bucket]
        n = sum(c[0] + c[1] for c in cells.values())
        pooled = (self._pooled[bucket] * n + 1.0) / (n + 2.0)
        m = self.prior_strength
        return s + m * pooled, f + m * (1.0 - pooled)

    def posterior_mean(self, bucket: tuple, action: int) -> float:
        a, b = self._alpha_beta(bucket, action)
        return a / (a + b)

    def _buckets(self, frame: pd.DataFrame) -> list[tuple]:
        return list(frame[list(self.bucket_cols)].itertuples(index=False, name=None))

    # -- acting -----------------------------------------------------------------------
    def act(self, frame: pd.DataFrame) -> np.ndarray:
        """Greedy action by posterior mean among eligible cells; `ABSTAIN` where there is none."""
        out = np.full(len(frame), ABSTAIN, dtype=int)
        for i, bucket in enumerate(self._buckets(frame)):
            acts = self.eligible(bucket)
            if acts:
                means = [self.posterior_mean(bucket, a) for a in acts]
                out[i] = acts[int(np.argmax(means))]  # ties go to the lowest action: deterministic
        return out

    def sample_actions(
        self, frame: pd.DataFrame, rng: np.random.Generator | None = None
    ) -> np.ndarray:
        raise NotImplementedError


class ThompsonPolicy(_BetaBucketPolicy):
    """Thompson sampling: draw each eligible arm's rate from its Beta posterior, take the max."""

    def sample_actions(
        self, frame: pd.DataFrame, rng: np.random.Generator | None = None
    ) -> np.ndarray:
        rng = np.random.default_rng(self.seed) if rng is None else rng
        out = np.full(len(frame), ABSTAIN, dtype=int)
        for i, bucket in enumerate(self._buckets(frame)):
            acts = self.eligible(bucket)
            if acts:
                draws = [rng.beta(*self._alpha_beta(bucket, a)) for a in acts]
                out[i] = acts[int(np.argmax(draws))]
        return out


class EpsilonGreedyPolicy(_BetaBucketPolicy):
    """Epsilon-greedy: the greedy arm with probability 1 - epsilon, else a uniform eligible arm."""

    def __init__(self, bucket_cols: Sequence[str], epsilon: float = 0.1, **kw) -> None:
        super().__init__(bucket_cols, **kw)
        if not 0.0 <= epsilon <= 1.0:
            raise ValueError("epsilon must be in [0, 1]")
        self.epsilon = float(epsilon)

    def sample_actions(
        self, frame: pd.DataFrame, rng: np.random.Generator | None = None
    ) -> np.ndarray:
        rng = np.random.default_rng(self.seed) if rng is None else rng
        greedy = self.act(frame)
        out = greedy.copy()
        for i, bucket in enumerate(self._buckets(frame)):
            acts = self.eligible(bucket)
            if acts and rng.random() < self.epsilon:
                out[i] = acts[int(rng.integers(len(acts)))]
        return out
