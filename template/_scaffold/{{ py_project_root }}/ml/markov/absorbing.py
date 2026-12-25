"""Absorbing-chain analysis: fundamental matrix, absorption probabilities, expected steps.

A state is absorbing when its support row is only a self-loop. Reachability of an
absorbing state from every transient state is checked on the graph before any solve.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from scipy.sparse import csr_matrix
from scipy.sparse.csgraph import breadth_first_order

from .chain import MarkovChain, Refusal


@dataclass(frozen=True, eq=False)
class AbsorbingAnalysis:
    transient: tuple[str, ...]
    absorbing: tuple[str, ...]
    fundamental: np.ndarray  # N = (I - Q)^-1
    absorption_probs: np.ndarray  # B = N R, rows transient, columns absorbing
    expected_steps: np.ndarray  # t = N 1


def absorbing_split(chain: MarkovChain) -> tuple[list[int], list[int]]:
    """Index lists (transient, absorbing), each in state order."""
    sup = chain.support_
    absorbing = [i for i in range(len(chain.states)) if sup[i].sum() == 1 and sup[i, i]]
    rest = [i for i in range(len(chain.states)) if i not in absorbing]
    return rest, absorbing


def analyse_absorbing(chain: MarkovChain) -> AbsorbingAnalysis | Refusal:
    t_idx, a_idx = absorbing_split(chain)
    if not a_idx:
        return Refusal("no absorbing state")
    if not t_idx:
        return Refusal("no transient state")
    reverse = csr_matrix(chain.support_.T)
    reach: set[int] = set()
    for a in a_idx:
        reach.update(int(i) for i in breadth_first_order(reverse, a, return_predecessors=False))
    stuck = [chain.states[i] for i in t_idx if i not in reach]
    if stuck:
        return Refusal(f"transient states that cannot reach absorption: {stuck}")
    P = chain.transition_matrix
    Q = P[np.ix_(t_idx, t_idx)]
    R = P[np.ix_(t_idx, a_idx)]
    N = np.linalg.solve(np.eye(len(t_idx)) - Q, np.eye(len(t_idx)))
    return AbsorbingAnalysis(
        transient=tuple(chain.states[i] for i in t_idx),
        absorbing=tuple(chain.states[i] for i in a_idx),
        fundamental=N,
        absorption_probs=N @ R,
        expected_steps=N @ np.ones(len(t_idx)),
    )
