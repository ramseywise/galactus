"""Removal-effect attribution on a hand-worked customer journey.

P: start->A .6, start->B .4; A->conv .5, A->B .2, A->churn .3; B->conv .25, B->churn .75.
P(conv) = .6*(.5 + .2*.25) + .4*.25 = .43
Remove A (inbound redirected to churn): P = .4*.25 = .10 -> effect 1 - .10/.43 = .7674
Remove B: P = .6*.5 = .30 -> effect 1 - .30/.43 = .3023
Shares: .7674/(.7674+.3023) = .7174 and .2826.
"""

from __future__ import annotations

import dataclasses

import numpy as np
import pytest

from ml.markov import Attribution, MarkovChain, Refusal, removal_effects

RAW_A = 1 - 0.10 / 0.43
RAW_B = 1 - 0.30 / 0.43


def _pairs(counts):
    return [[a, b] for (a, b), n in counts.items() for _ in range(n)]


COUNTS = {
    ("start", "A"): 6, ("start", "B"): 4,
    ("A", "conv"): 5, ("A", "B"): 2, ("A", "churn"): 3,
    ("B", "conv"): 1, ("B", "churn"): 3,
}  # fmt: skip


def journey_chain(seqs=None) -> MarkovChain:
    chain = MarkovChain.fit(seqs or _pairs(COUNTS), absorbing=("conv", "churn"))
    assert isinstance(chain, MarkovChain)
    return chain


def test_removal_effects_hand_values():
    out = removal_effects(journey_chain(), start="start", conversion="conv", churn="churn")
    assert isinstance(out, Attribution)
    assert out.p_conversion == pytest.approx(0.43, abs=1e-12)
    assert out.raw_effects["A"] == pytest.approx(RAW_A, abs=1e-12)
    assert out.raw_effects["B"] == pytest.approx(RAW_B, abs=1e-12)
    assert round(out.raw_effects["A"], 4) == 0.7674
    assert round(out.raw_effects["B"], 4) == 0.3023
    assert out.shares["A"] == pytest.approx(RAW_A / (RAW_A + RAW_B), abs=1e-12)
    assert round(out.shares["A"], 4) == 0.7174
    assert round(out.shares["B"], 4) == 0.2826
    assert sum(out.shares.values()) == pytest.approx(1.0, abs=1e-12)
    assert out.negative == {}
    assert set(out.raw_effects) == {"A", "B"}


def test_journeys_path_reproduces_same_numbers():
    """Count-exact sample of 100 real multi-step journeys: same P as COUNTS (x10)."""
    paths = (
        [["start", "A", "conv"]] * 30
        + [["start", "A", "churn"]] * 18
        + [["start", "A", "B", "conv"]] * 4
        + [["start", "A", "B", "churn"]] * 8
        + [["start", "B", "conv"]] * 9
        + [["start", "B", "churn"]] * 31
    )
    chain = journey_chain(paths)
    ref = journey_chain()
    np.testing.assert_allclose(chain.transition_matrix, ref.transition_matrix, atol=1e-12)
    out = removal_effects(chain, start="start", conversion="conv", churn="churn")
    assert isinstance(out, Attribution)
    assert out.p_conversion == pytest.approx(0.43, abs=1e-12)
    assert out.raw_effects["A"] == pytest.approx(RAW_A, abs=1e-12)
    assert out.shares["B"] == pytest.approx(RAW_B / (RAW_A + RAW_B), abs=1e-12)


@pytest.mark.parametrize("bad", ["start", "conv", "churn"])
def test_removing_start_or_absorbing_state_is_refused(bad):
    out = removal_effects(
        journey_chain(), start="start", conversion="conv", churn="churn", states=(bad,)
    )
    assert isinstance(out, Refusal)
    assert bad in out.reason


def test_unknown_state_in_arguments_refuses():
    chain = journey_chain()
    assert isinstance(
        removal_effects(chain, start="nope", conversion="conv", churn="churn"), Refusal
    )
    assert isinstance(
        removal_effects(chain, start="start", conversion="conv", churn="churn", states=("Z",)),
        Refusal,
    )


def test_conversion_equal_to_churn_refuses():
    chain = journey_chain()
    out = removal_effects(chain, start="start", conversion="churn", churn="churn")
    assert isinstance(out, Refusal)


def test_conversion_unreachable_refuses():
    seqs = _pairs({("start", "A"): 1, ("A", "churn"): 1, ("start", "conv"): 0})
    # conv is declared absorbing and observed only as a target elsewhere
    seqs += [["conv", "conv"]]
    chain = MarkovChain.fit(seqs, absorbing=("conv", "churn"))
    assert isinstance(chain, MarkovChain)
    out = removal_effects(chain, start="start", conversion="conv", churn="churn")
    assert isinstance(out, Refusal)
    assert "P(conversion)" in out.reason


def test_pure_leak_state_has_zero_effect_and_no_share():
    """Redirecting to churn can only lower P(conv), so raw effects are never negative.

    The negative bucket is defensive; a state that only leaks to churn has raw effect 0
    and is reported with it but gets no share (shares cover positive effects only).
    start->conv .5, start->L .25, start->M .25; L->churn 1; M->conv 1. P(conv)=.75.
    Remove L: .5+.25=.75 -> 0. Remove M: .5 -> 1-.5/.75 = 1/3.
    """
    P = np.array(
        [
            # start   L     M   conv churn
            [0.0, 0.25, 0.25, 0.5, 0.0],
            [0.0, 0.0, 0.0, 0.0, 1.0],
            [0.0, 0.0, 0.0, 1.0, 0.0],
            [0.0, 0.0, 0.0, 1.0, 0.0],
            [0.0, 0.0, 0.0, 0.0, 1.0],
        ]
    )
    chain = MarkovChain.from_matrix(P, ("start", "L", "M", "conv", "churn"))
    out = removal_effects(chain, start="start", conversion="conv", churn="churn")
    assert isinstance(out, Attribution)
    assert out.p_conversion == pytest.approx(0.75, abs=1e-12)
    assert out.raw_effects["L"] == pytest.approx(0.0, abs=1e-12)
    assert out.raw_effects["M"] == pytest.approx(1 / 3, abs=1e-12)
    assert out.shares == {"M": pytest.approx(1.0)}
    assert out.negative == {}


def test_cyclic_journey_removal_effects_hand_values():
    """start->B 1; B->A .5, B->conv .5; A->B .5, A->churn .5.

    x=P(conv from B): x = .5 + .5*a, a = .5*x  =>  x = 2/3.
    Remove A: B->conv .5, rest to churn => .5, effect 1 - .5/(2/3) = .25.
    Remove B: start->B goes to churn => 0, effect 1.
    """
    P = np.array(
        [
            # start   A     B   conv churn
            [0.0, 0.0, 1.0, 0.0, 0.0],
            [0.0, 0.0, 0.5, 0.0, 0.5],
            [0.0, 0.5, 0.0, 0.5, 0.0],
            [0.0, 0.0, 0.0, 1.0, 0.0],
            [0.0, 0.0, 0.0, 0.0, 1.0],
        ]
    )
    chain = MarkovChain.from_matrix(P, ("start", "A", "B", "conv", "churn"))
    out = removal_effects(chain, start="start", conversion="conv", churn="churn")
    assert isinstance(out, Attribution)
    assert out.p_conversion == pytest.approx(2 / 3, abs=1e-12)
    assert out.raw_effects["A"] == pytest.approx(0.25, abs=1e-12)
    assert out.raw_effects["B"] == pytest.approx(1.0, abs=1e-12)
    assert out.shares["A"] == pytest.approx(0.25 / 1.25, abs=1e-12)


def test_attribution_is_frozen():
    out = removal_effects(journey_chain(), start="start", conversion="conv", churn="churn")
    assert dataclasses.is_dataclass(out)
    with pytest.raises(dataclasses.FrozenInstanceError):
        out.p_conversion = 0.0  # type: ignore[misc]
