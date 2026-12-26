"""Absorbing-chain analysis against gambler's ruin closed forms (N=4 states 0..4)."""

from __future__ import annotations

import dataclasses

import numpy as np
import pytest

from ml.markov import AbsorbingAnalysis, MarkovChain, Refusal, analyse_absorbing

STATES = ("0", "1", "2", "3", "4")


def ruin(up: int, down: int) -> MarkovChain:
    """Counts up:down give p = up/(up+down) exactly. 0 and 4 are absorbing."""
    seqs = []
    for i in (1, 2, 3):
        seqs += [[str(i), str(i + 1)]] * up + [[str(i), str(i - 1)]] * down
    chain = MarkovChain.fit(seqs, absorbing=("0", "4"), states=STATES)
    assert isinstance(chain, MarkovChain)
    return chain


def test_fair_gambler_absorption_and_expected_steps():
    out = analyse_absorbing(ruin(1, 1))
    assert isinstance(out, AbsorbingAnalysis)
    assert out.transient == ("1", "2", "3")
    assert out.absorbing == ("0", "4")
    # P(reach 4 from i) = i/4 ; expected steps i(4-i)
    np.testing.assert_allclose(out.absorption_probs[:, 1], [0.25, 0.5, 0.75], atol=1e-12)
    np.testing.assert_allclose(out.absorption_probs[:, 0], [0.75, 0.5, 0.25], atol=1e-12)
    np.testing.assert_allclose(out.expected_steps, [3, 4, 3], atol=1e-12)


def test_biased_gambler_hand_values():
    out = analyse_absorbing(ruin(3, 2))  # p=0.6, q=0.4, r=q/p=2/3
    assert isinstance(out, AbsorbingAnalysis)
    r = 2 / 3
    expected = [(1 - r**i) / (1 - r**4) for i in (1, 2, 3)]
    np.testing.assert_allclose(out.absorption_probs[:, 1], expected, atol=1e-12)
    assert out.absorption_probs[1, 1] == pytest.approx(9 / 13, abs=1e-12)  # 0.6923...
    # expected duration: i/(q-p) - (N/(q-p)) * (1-r^i)/(1-r^N), q-p = -0.2
    d = [i / (0.4 - 0.6) - (4 / (0.4 - 0.6)) * (1 - r**i) / (1 - r**4) for i in (1, 2, 3)]
    np.testing.assert_allclose(out.expected_steps, d, atol=1e-12)


def test_fundamental_matrix_inverts_i_minus_q_and_rows_of_b_sum_to_one():
    chain = ruin(3, 2)
    out = analyse_absorbing(chain)
    assert isinstance(out, AbsorbingAnalysis)
    idx = [chain.states.index(s) for s in out.transient]
    Q = chain.transition_matrix[np.ix_(idx, idx)]
    np.testing.assert_allclose((np.eye(3) - Q) @ out.fundamental, np.eye(3), atol=1e-12)
    np.testing.assert_allclose(out.absorption_probs.sum(axis=1), 1.0, atol=1e-12)
    np.testing.assert_allclose(out.expected_steps, out.fundamental.sum(axis=1), atol=1e-12)


def test_analysis_is_a_frozen_dataclass():
    out = analyse_absorbing(ruin(1, 1))
    assert dataclasses.is_dataclass(out)
    with pytest.raises(dataclasses.FrozenInstanceError):
        out.transient = ()  # type: ignore[misc]


def test_chain_without_absorbing_state_refuses():
    chain = MarkovChain.fit([["A", "B"], ["B", "A"], ["A", "A"]])
    assert isinstance(chain, MarkovChain)
    out = analyse_absorbing(chain)
    assert isinstance(out, Refusal)
    assert "no absorbing" in out.reason


def test_transient_state_that_cannot_reach_absorption_refuses_naming_it():
    # X<->Y is a closed 2-cycle; S leads into it; D is absorbing but unreachable from X, Y
    seqs = [["S", "X"], ["X", "Y"], ["Y", "X"], ["S", "D"]]
    chain = MarkovChain.fit(seqs, absorbing=("D",))
    assert isinstance(chain, MarkovChain)
    out = analyse_absorbing(chain)
    assert isinstance(out, Refusal)
    assert "X" in out.reason and "Y" in out.reason
    assert "S" not in out.reason.split("[")[1]


def test_alpha_with_declared_absorbing_refuses_at_fit():
    seqs = [["1", "0"], ["1", "2"], ["2", "1"]]
    out = MarkovChain.fit(seqs, alpha=0.5, absorbing=("0",))
    assert isinstance(out, Refusal)
