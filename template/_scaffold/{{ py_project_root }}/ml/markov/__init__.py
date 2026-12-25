"""Classical discrete-time Markov chains: fit, structure checks, absorbing analysis, attribution.

numpy and scipy only. Fitted from state sequences with optional additive smoothing.
Structure (irreducible, period, absorbing) is read from raw transition counts, never
from the smoothed matrix. What cannot be answered comes back as ``Refusal`` (the fit or
structure does not support the question) or ``Abstain`` (unseen state, zero-probability
step); nothing is silently mapped.

Not built: hidden Markov models (need hmmlearn, a new dependency), continuous-time and
higher-order chains, Bayesian priors beyond additive smoothing, Shapley/multi-touch
attribution.
"""

from .absorbing import AbsorbingAnalysis, analyse_absorbing
from .attribution import Attribution, removal_effects
from .chain import Abstain, MarkovChain, Refusal, Stationary

__all__ = [
    "AbsorbingAnalysis",
    "Abstain",
    "Attribution",
    "MarkovChain",
    "Refusal",
    "Stationary",
    "analyse_absorbing",
    "removal_effects",
]
