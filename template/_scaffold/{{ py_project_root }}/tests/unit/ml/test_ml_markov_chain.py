"""MarkovChain core: fit, structure checks, stationary, likelihood, simulation.

Every number is a closed form or a hand-worked value. The two-state chain has
a=P(A->B)=0.2, b=P(B->A)=0.4, so pi=(b, a)/(a+b)=(2/3, 1/3) and lambda2=1-a-b=0.4.
"""

from __future__ import annotations

import dataclasses
import math

import numpy as np
import pytest

from ml.markov import Abstain, MarkovChain, Refusal, Stationary


def pairs(counts: dict[tuple[str, str], int]) -> list[list[str]]:
    """One two-element sequence per observed transition: counts are exact."""
    return [[a, b] for (a, b), n in counts.items() for _ in range(n)]


TWO = {("A", "A"): 8, ("A", "B"): 2, ("B", "A"): 4, ("B", "B"): 6}


def two_state(**kw) -> MarkovChain:
    chain = MarkovChain.fit(pairs(TWO), **kw)
    assert isinstance(chain, MarkovChain)
    return chain


def test_fit_counts_equal_hand_count_and_rows_sum_to_one():
    seqs = [["A", "B", "A", "A"], ["B", "B", "A"]]
    # transitions: A->B, B->A, A->A, B->B, B->A
    chain = MarkovChain.fit(seqs)
    assert isinstance(chain, MarkovChain)
    assert chain.states == ("A", "B")
    np.testing.assert_array_equal(chain.counts_, [[1, 1], [2, 1]])
    np.testing.assert_allclose(chain.transition_matrix, [[0.5, 0.5], [2 / 3, 1 / 3]], atol=1e-12)
    np.testing.assert_allclose(chain.transition_matrix.sum(axis=1), 1.0, atol=1e-12)


def test_laplace_smoothing_hand_value():
    chain = MarkovChain.fit([["A", "B", "A", "A"], ["B", "B", "A"]], alpha=1.0)
    assert isinstance(chain, MarkovChain)
    # counts + 1 = [[2, 2], [3, 2]]
    np.testing.assert_allclose(chain.transition_matrix, [[0.5, 0.5], [0.6, 0.4]], atol=1e-12)


def test_negative_alpha_is_malformed_input():
    with pytest.raises(ValueError):
        MarkovChain.fit([["A", "B"]], alpha=-0.1)


def test_two_state_stationary_closed_form():
    result = two_state().stationary()
    assert isinstance(result, Stationary)
    np.testing.assert_allclose(result.pi, [2 / 3, 1 / 3], atol=1e-9)
    assert result.states == ("A", "B")
    assert result.residual < 1e-8


def test_n_step_matches_hand_computed_two_step_matrix():
    chain = two_state()
    # P = [[.8,.2],[.4,.6]]; P^2 = [[.72,.28],[.56,.44]] by hand
    np.testing.assert_allclose(chain.n_step(2), [[0.72, 0.28], [0.56, 0.44]], atol=1e-12)
    np.testing.assert_allclose(chain.n_step(2), np.linalg.matrix_power(chain.transition_matrix, 2))
    np.testing.assert_allclose(chain.n_step(0), np.eye(2))
    np.testing.assert_allclose(chain.n_step(200, start="A"), [2 / 3, 1 / 3], atol=1e-9)
    np.testing.assert_allclose(chain.n_step(1, start="B"), [0.4, 0.6], atol=1e-12)


def test_n_step_unseen_start_abstains():
    out = two_state().n_step(3, start="Z")
    assert isinstance(out, Abstain)
    assert "Z" in out.reason


def test_reducible_chain_stationary_refuses_naming_classes():
    chain = MarkovChain.fit(pairs({("A", "B"): 1, ("B", "B"): 1, ("B", "C"): 0, ("C", "C"): 1}))
    assert isinstance(chain, MarkovChain)
    assert not chain.is_irreducible()
    out = chain.stationary()
    assert isinstance(out, Refusal)
    assert "A" in out.reason and "C" in out.reason


def test_smoothing_does_not_hide_reducibility():
    """FA-001: structure reads raw counts, so alpha=1 cannot make a reducible chain irreducible."""
    counts = {("A", "B"): 3, ("B", "B"): 2, ("C", "C"): 2, ("C", "B"): 1}
    plain = MarkovChain.fit(pairs(counts))
    smooth = MarkovChain.fit(pairs(counts), alpha=1.0)
    assert isinstance(plain, MarkovChain) and isinstance(smooth, MarkovChain)
    assert (smooth.transition_matrix > 0).all()  # smoothing fills every cell
    assert not smooth.is_irreducible()
    assert isinstance(smooth.stationary(), Refusal)
    assert isinstance(smooth.limiting_distribution(), Refusal)
    assert isinstance(smooth.period(), Refusal)


def test_periodic_two_cycle():
    chain = MarkovChain.fit(pairs({("A", "B"): 3, ("B", "A"): 3}))
    assert isinstance(chain, MarkovChain)
    assert chain.period() == 2
    assert isinstance(chain.limiting_distribution(), Refusal)
    st = chain.stationary()
    assert isinstance(st, Stationary)
    np.testing.assert_allclose(st.pi, [0.5, 0.5], atol=1e-9)


def test_aperiodic_limiting_distribution_returns():
    chain = two_state()
    assert chain.period() == 1
    lim = chain.limiting_distribution()
    assert isinstance(lim, Stationary)
    np.testing.assert_allclose(lim.pi, [2 / 3, 1 / 3], atol=1e-9)


def test_period_refuses_on_reducible_but_class_periods_answers():
    """FA-006: transient X with a self-loop feeding a 2-cycle A<->B."""
    chain = MarkovChain.fit(pairs({("X", "X"): 1, ("X", "A"): 1, ("A", "B"): 1, ("B", "A"): 1}))
    assert isinstance(chain, MarkovChain)
    assert isinstance(chain.period(), Refusal)
    assert isinstance(chain.limiting_distribution(), Refusal)
    assert chain.class_periods() == {("A", "B"): 2, ("X",): 1}


def test_class_period_of_loopless_transient_state_is_zero():
    chain = MarkovChain.fit(pairs({("X", "A"): 1, ("A", "A"): 1}))
    assert isinstance(chain, MarkovChain)
    assert chain.class_periods() == {("X",): 0, ("A",): 1}


def test_near_reducible_chain_records_residual_or_refuses():
    """FA-005: a 1e-12 bridge. The value is never returned without its residual."""
    P = np.array([[1 - 1e-12, 1e-12], [1e-12, 1 - 1e-12]])
    chain = MarkovChain.from_matrix(P, ("A", "B"))
    out = chain.stationary()
    if isinstance(out, Refusal):
        assert out.reason.startswith("ill-conditioned")
    else:
        assert isinstance(out, Stationary)
        assert isinstance(out.residual, float)
        assert out.residual < 1e-8
    assert "residual" in {f.name for f in dataclasses.fields(Stationary)}


def test_log_likelihood_hand_sum():
    chain = two_state()
    seq = ["A", "A", "B", "B", "A"]  # A->A .8, A->B .2, B->B .6, B->A .4
    expected = math.log(0.8) + math.log(0.2) + math.log(0.6) + math.log(0.4)
    assert chain.log_likelihood(seq) == pytest.approx(expected, abs=1e-12)
    ll = chain.log_likelihood(seq, initial={"A": 0.5, "B": 0.5})
    assert ll == pytest.approx(expected + math.log(0.5), abs=1e-12)


def test_unseen_state_abstains_and_is_never_mapped():
    chain = two_state()
    out = chain.log_likelihood(["A", "Z", "B"])
    assert isinstance(out, Abstain)
    assert "Z" in out.reason
    nxt = chain.predict_next("Z")
    assert isinstance(nxt, Abstain)
    assert chain.predict_next("A") == "A"
    assert chain.predict_next("B") == "B"  # B row is (.4, .6)


def test_zero_probability_transition_abstains_not_minus_inf():
    """FA-007: an unobserved transition at alpha=0 has probability 0."""
    chain = MarkovChain.fit(pairs({("A", "B"): 1, ("B", "A"): 1, ("B", "B"): 1}))
    assert isinstance(chain, MarkovChain)
    out = chain.log_likelihood(["A", "A"])
    assert isinstance(out, Abstain)
    assert "A->A" in out.reason


def test_short_sequence_without_initial_abstains():
    """FA-008."""
    chain = two_state()
    out = chain.log_likelihood(["A"])
    assert isinstance(out, Abstain)
    assert out.reason == "no transitions to score"
    assert chain.log_likelihood(["A"], initial={"A": 0.5, "B": 0.5}) == pytest.approx(math.log(0.5))


def test_empty_sequence_to_score_is_malformed():
    with pytest.raises(ValueError):
        two_state().log_likelihood([])


@pytest.mark.parametrize("seqs", [[], [["A"]], [[], ["B"]]])
def test_fit_with_no_transitions_refuses(seqs):
    out = MarkovChain.fit(seqs)
    assert isinstance(out, Refusal)
    assert out.reason == "no transitions"


def test_dead_end_state_refuses_and_declaring_it_absorbing_fits():
    """FA-002: a state with no observed exit is never silently given a row."""
    seqs = pairs({("A", "B"): 2, ("B", "A"): 1, ("B", "D"): 1})
    out = MarkovChain.fit(seqs)
    assert isinstance(out, Refusal)
    assert "no observed exit" in out.reason and "D" in out.reason
    smoothed = MarkovChain.fit(seqs, alpha=1.0)
    assert isinstance(smoothed, Refusal)  # smoothing does not invent an exit either
    ok = MarkovChain.fit(seqs, absorbing=("D",))
    assert isinstance(ok, MarkovChain)
    d = ok.states.index("D")
    expected = np.zeros(3)
    expected[d] = 1.0
    np.testing.assert_array_equal(ok.transition_matrix[d], expected)


def test_absorbing_with_observed_exit_refuses():
    out = MarkovChain.fit(pairs({("A", "B"): 1, ("B", "A"): 1}), absorbing=("B",))
    assert isinstance(out, Refusal)
    assert "B" in out.reason


def test_alpha_with_absorbing_refuses_not_raises():
    """FA-010: smoothing would make absorbing states leak."""
    seqs = pairs({("A", "B"): 1, ("A", "D"): 1, ("B", "A"): 1})
    out = MarkovChain.fit(seqs, alpha=1.0, absorbing=("D",))
    assert isinstance(out, Refusal)
    assert "alpha" in out.reason


def test_undeclared_and_unobserved_states_refuse():
    """FA-003."""
    seqs = pairs({("A", "B"): 1, ("B", "A"): 1})
    undeclared = MarkovChain.fit(seqs, states=("A",))
    assert isinstance(undeclared, Refusal)
    assert undeclared.reason == "undeclared states: ['B']"
    unobserved = MarkovChain.fit(seqs, states=("A", "B", "Q"))
    assert isinstance(unobserved, Refusal)
    assert unobserved.reason == "declared but unobserved: ['Q']"
    ok = MarkovChain.fit(seqs, states=("B", "A"))
    assert isinstance(ok, MarkovChain)
    assert ok.states == ("B", "A")


def test_results_are_frozen_dataclasses_with_reason():
    for cls in (Abstain, Refusal):
        item = cls("why")
        assert dataclasses.is_dataclass(item) and item.reason == "why"
        with pytest.raises(dataclasses.FrozenInstanceError):
            item.reason = "other"  # type: ignore[misc]


def test_simulate_is_reproducible_and_frequencies_match_stationary():
    """Seed 0, n=20,000.

    Tolerance 4 sigma with the autocorrelation-corrected variance
    sigma^2 = pi(1-pi)/n * (1+l2)/(1-l2), l2 = 0.4:
    sigma = sqrt((2/9)/20000 * 1.4/0.6) = 0.005089, tolerance = 0.02036.
    """
    chain = two_state()
    a = chain.simulate(20_000, "A", seed=0)
    b = chain.simulate(20_000, "A", seed=0)
    assert a == b
    assert len(a) == 20_001 and a[0] == "A"
    assert a != chain.simulate(20_000, "A", seed=1)
    sigma = math.sqrt((2 / 3) * (1 / 3) / 20_000 * (1 + 0.4) / (1 - 0.4))
    assert abs(a.count("A") / len(a) - 2 / 3) < 4 * sigma


def test_simulate_unseen_start_abstains():
    assert isinstance(two_state().simulate(5, "Z", seed=0), Abstain)
