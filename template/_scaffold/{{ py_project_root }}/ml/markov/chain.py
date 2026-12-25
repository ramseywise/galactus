"""Discrete-time Markov chain fitted from state sequences.

Structure (irreducible, period, absorbing) is read from ``support_``, the raw
transition counts before smoothing, never from the smoothed matrix. Anything the
chain cannot answer comes back as ``Refusal`` (a structural fact about the fit)
or ``Abstain`` (a query about a state or transition the chain has no basis for);
nothing is silently mapped, made uniform or returned as NaN/-inf.
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import numpy as np
from scipy.sparse import csr_matrix
from scipy.sparse.csgraph import connected_components


@dataclass(frozen=True)
class Abstain:
    """A query the chain has no basis to answer (unseen state, zero-probability step)."""

    reason: str


@dataclass(frozen=True)
class Refusal:
    """A fit or structure the requested computation is not defined for."""

    reason: str


@dataclass(frozen=True, eq=False)
class Stationary:
    """A stationary vector with the residual of the solve that produced it."""

    pi: np.ndarray
    states: tuple[str, ...]
    residual: float


_TOL_NEG = 1e-12
_TOL_SUM = 1e-9
_TOL_RES = 1e-8


def _classes(support: np.ndarray) -> tuple[int, np.ndarray]:
    n, labels = connected_components(csr_matrix(support), directed=True, connection="strong")
    return int(n), labels


class MarkovChain:
    """Row-stochastic transition matrix over named states."""

    def __init__(
        self,
        states: tuple[str, ...],
        matrix: np.ndarray,
        counts: np.ndarray | None,
        support: np.ndarray,
        alpha: float = 0.0,
    ):
        self.states = states
        self.transition_matrix = matrix
        self.counts_ = counts
        self.support_ = support
        self.alpha = alpha
        self._index = {s: i for i, s in enumerate(states)}

    # ---- construction -------------------------------------------------
    @classmethod
    def fit(
        cls,
        sequences: Sequence[Sequence[str]],
        alpha: float = 0.0,
        states: Sequence[str] | None = None,
        absorbing: Sequence[str] = (),
    ) -> MarkovChain | Refusal:
        if alpha < 0:
            raise ValueError("alpha must be >= 0")
        seqs = [list(s) for s in sequences]
        observed = sorted({s for seq in seqs for s in seq})
        n_trans = sum(max(len(seq) - 1, 0) for seq in seqs)
        if n_trans == 0:
            return Refusal("no transitions")
        if states is None:
            names = tuple(observed)
        else:
            names = tuple(states)
            undeclared = [s for s in observed if s not in names]
            if undeclared:
                return Refusal(f"undeclared states: {undeclared}")
            unobserved = [s for s in names if s not in set(observed)]
            if unobserved:
                return Refusal(f"declared but unobserved: {unobserved}")
        index = {s: i for i, s in enumerate(names)}
        absorbing = tuple(absorbing)
        unknown = [s for s in absorbing if s not in index]
        if unknown:
            return Refusal(f"declared but unobserved: {unknown}")
        if absorbing and alpha > 0:
            return Refusal("alpha > 0 with absorbing states: smoothing would leak out of them")

        k = len(names)
        counts = np.zeros((k, k))
        for seq in seqs:
            for a, b in itertools.pairwise(seq):
                counts[index[a], index[b]] += 1

        support = counts > 0
        matrix = np.zeros((k, k))
        dead = []
        for s in names:
            i = index[s]
            if s in absorbing:
                if counts[i].sum() - counts[i, i] > 0:
                    return Refusal(f"absorbing state {s!r} has observed exits")
                matrix[i, i] = 1.0
                support[i] = False
                support[i, i] = True
            elif counts[i].sum() == 0:
                dead.append(s)
        if dead:
            return Refusal(f"no observed exit from: {dead}")
        for s in names:
            if s in absorbing:
                continue
            i = index[s]
            row = counts[i] + alpha
            matrix[i] = row / row.sum()
        return cls(names, matrix, counts, support, alpha)

    @classmethod
    def from_matrix(cls, matrix: np.ndarray, states: Sequence[str]) -> MarkovChain:
        """Build from a known stochastic matrix; structure is read from ``P > 0``."""
        P = np.asarray(matrix, dtype=float)
        names = tuple(states)
        if P.shape != (len(names), len(names)) or len(set(names)) != len(names):
            raise ValueError("matrix must be square over distinct state names")
        if (P < 0).any() or not np.allclose(P.sum(axis=1), 1.0, atol=_TOL_SUM):
            raise ValueError("rows must be non-negative and sum to 1")
        return cls(names, P, None, P > 0)

    # ---- structure ----------------------------------------------------
    def _class_members(self) -> list[list[int]]:
        n, labels = _classes(self.support_)
        return [[i for i in range(len(self.states)) if labels[i] == c] for c in range(n)]

    def is_irreducible(self) -> bool:
        return _classes(self.support_)[0] == 1

    def _reducible_refusal(self) -> Refusal:
        groups = [[self.states[i] for i in c] for c in self._class_members()]
        return Refusal(f"reducible chain, communicating classes: {groups}")

    def class_periods(self) -> dict[tuple[str, ...], int]:
        """Period of each communicating class; 0 for a class with no cycle."""
        out: dict[tuple[str, ...], int] = {}
        for members in self._class_members():
            inside = set(members)
            depth = {members[0]: 0}
            queue = [members[0]]
            for u in queue:
                for v in np.flatnonzero(self.support_[u]):
                    if int(v) in inside and int(v) not in depth:
                        depth[int(v)] = depth[u] + 1
                        queue.append(int(v))
            g = 0
            for u in members:
                for v in np.flatnonzero(self.support_[u]):
                    if int(v) in inside:
                        g = math.gcd(g, abs(depth[u] + 1 - depth[int(v)]))
            out[tuple(self.states[i] for i in members)] = g
        return out

    def period(self) -> int | Refusal:
        if not self.is_irreducible():
            return self._reducible_refusal()
        return next(iter(self.class_periods().values()))

    # ---- distributions ------------------------------------------------
    def n_step(self, n: int, start: str | None = None) -> np.ndarray | Abstain:
        if n < 0:
            raise ValueError("n must be >= 0")
        Pn = np.linalg.matrix_power(self.transition_matrix, n)
        if start is None:
            return Pn
        if start not in self._index:
            return Abstain(f"unseen state: {start!r}")
        return Pn[self._index[start]]

    def stationary(self) -> Stationary | Refusal:
        if not self.is_irreducible():
            return self._reducible_refusal()
        P = self.transition_matrix
        k = len(self.states)
        A = np.vstack([P.T - np.eye(k), np.ones((1, k))])
        b = np.r_[np.zeros(k), 1.0]
        pi = np.linalg.lstsq(A, b, rcond=None)[0]
        if (pi < -_TOL_NEG).any():
            return Refusal(f"ill-conditioned: residual {float(np.abs(pi @ P - pi).max()):.3g}")
        pi = np.clip(pi, 0.0, None)
        pi = pi / pi.sum()
        residual = float(np.abs(pi @ P - pi).max())
        if abs(pi.sum() - 1.0) > _TOL_SUM or residual > _TOL_RES:
            return Refusal(f"ill-conditioned: residual {residual:.3g}")
        return Stationary(pi=pi, states=self.states, residual=residual)

    def limiting_distribution(self) -> Stationary | Refusal:
        per = self.period()
        if isinstance(per, Refusal):
            return per
        if per != 1:
            return Refusal(f"periodic chain (period {per}): no limiting distribution")
        return self.stationary()

    # ---- scoring ------------------------------------------------------
    def predict_next(self, state: str) -> str | Abstain:
        if state not in self._index:
            return Abstain(f"unseen state: {state!r}")
        return self.states[int(np.argmax(self.transition_matrix[self._index[state]]))]

    def log_likelihood(
        self, sequence: Sequence[str], initial: Mapping[str, float] | None = None
    ) -> float | Abstain:
        seq = list(sequence)
        if not seq:
            raise ValueError("empty sequence")
        unseen = sorted({s for s in seq if s not in self._index})
        if unseen:
            return Abstain(f"unseen states: {unseen}")
        if len(seq) < 2 and initial is None:
            return Abstain("no transitions to score")
        total = 0.0
        if initial is not None:
            if any(v < 0 for v in initial.values()) or abs(sum(initial.values()) - 1) > _TOL_SUM:
                raise ValueError("initial must be a distribution")
            p0 = initial.get(seq[0], 0.0)
            if p0 <= 0:
                return Abstain(f"zero initial probability for {seq[0]!r}")
            total += math.log(p0)
        for a, b in itertools.pairwise(seq):
            p = self.transition_matrix[self._index[a], self._index[b]]
            if p <= 0:
                return Abstain(f"zero-probability transition {a}->{b} (unobserved at alpha=0)")
            total += math.log(p)
        return total

    def simulate(self, n: int, start: str, seed: int) -> list[str] | Abstain:
        if n < 0:
            raise ValueError("n must be >= 0")
        if start not in self._index:
            return Abstain(f"unseen state: {start!r}")
        rng = np.random.default_rng(seed)
        cum = np.cumsum(self.transition_matrix, axis=1)
        i = self._index[start]
        out = [start]
        for u in rng.random(n):
            i = min(int(np.searchsorted(cum[i], u, side="right")), len(self.states) - 1)
            out.append(self.states[i])
        return out


__all__ = ["Abstain", "MarkovChain", "Refusal", "Stationary"]
