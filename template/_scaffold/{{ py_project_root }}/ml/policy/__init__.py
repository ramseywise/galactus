"""Off-policy evaluation and offline bandit policies for logged decisions.

Offline only: estimators and policies fitted on a log, scored on a later window. There is
no online loop and no sequential RL here. Tested on a synthetic log with a known value.
"""

from .bandit import EpsilonGreedyPolicy, ThompsonPolicy
from .estimators import (
    NotApplicable,
    PairedResult,
    ValueResult,
    estimate_value,
    paired_difference,
    verdict,
)
from .propensity import ColumnGap, PropensityTable, conditional_gap, select_extra_keys
from .support import (
    ABSTAIN,
    MIN_COUNT,
    MIN_PROP,
    W_MAX,
    PropensityLeakError,
    Support,
    assert_fit_disjoint,
    check_support,
)

__all__ = [
    "ABSTAIN",
    "ColumnGap",
    "EpsilonGreedyPolicy",
    "MIN_COUNT",
    "MIN_PROP",
    "NotApplicable",
    "PairedResult",
    "PropensityLeakError",
    "PropensityTable",
    "Support",
    "ThompsonPolicy",
    "ValueResult",
    "W_MAX",
    "assert_fit_disjoint",
    "check_support",
    "conditional_gap",
    "estimate_value",
    "paired_difference",
    "select_extra_keys",
    "verdict",
]
