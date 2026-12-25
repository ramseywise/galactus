"""Offline bandit policies: shrinkage against thin cells, support, determinism (synthetic only)."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from ml.policy import ABSTAIN, EpsilonGreedyPolicy, PropensityTable, ThompsonPolicy, check_support
from ml.policy.synthetic import make_log


def bucket_frame(cells: dict[int, tuple[int, int]], bucket: str = "A") -> pd.DataFrame:
    """Rows for one bucket: action -> (n rows, n successes)."""
    rows = []
    for action, (n, k) in cells.items():
        rows += [{"b": bucket, "hour": action, "picked_up": 1}] * k
        rows += [{"b": bucket, "hour": action, "picked_up": 0}] * (n - k)
    return pd.DataFrame(rows)


def test_thin_lucky_cell_does_not_win_after_shrinkage():
    """A 6-row cell with 6 of 6 pickups: the raw-mean argmax picks it, the shrunk policy does not.
    min_count=1 here, so the shrinkage alone is what is tested."""
    train = bucket_frame({1: (200, 140), 2: (200, 80), 3: (6, 6)})
    raw = train.groupby("hour")["picked_up"].mean()
    assert raw.idxmax() == 3
    pol = ThompsonPolicy(["b"], min_count=1, prior_strength=30.0).fit(train)
    assert pol.act(pd.DataFrame({"b": ["A"]}))[0] == 1


def test_min_count_excludes_thin_cells():
    train = bucket_frame({1: (200, 100), 3: (6, 6)})
    pol = EpsilonGreedyPolicy(["b"], min_count=30).fit(train)
    assert pol.eligible(("A",)) == [1]
    assert pol.act(pd.DataFrame({"b": ["A"]}))[0] == 1


def test_policy_only_picks_supported_cells():
    lg = make_log(n_users=500, per_user=8, seed=3)
    train = lg.frame[lg.frame["t"] < 5]
    test = lg.frame[lg.frame["t"] >= 5]
    table = PropensityTable.fit(train, keys=("state", "hour"))
    allowed = table.cells[(table.cells["propensity"] >= 0.05) & (table.cells["count"] >= 30)]
    pol = ThompsonPolicy(["state"], min_count=30).fit(train, allowed=allowed)
    acts = pol.act(test)
    assert (acts != ABSTAIN).all()
    # scoreable by construction: the support check on the policy's own actions passes
    assert check_support(table, test, acts).ok
    # a hand-written external list of hours is not scoreable
    assert not check_support(table, test, np.full(len(test), 23)).ok


def test_unseen_state_abstains_and_is_counted():
    train = bucket_frame({1: (100, 50), 2: (100, 40)})
    pol = ThompsonPolicy(["b"], min_count=30).fit(train)
    ctx = pd.DataFrame({"b": ["A", "ZZ", "A", "QQ"]})
    acts = pol.act(ctx)
    assert list(acts == ABSTAIN) == [False, True, False, True]
    assert int((acts == ABSTAIN).sum()) == 2


def test_bucket_with_no_eligible_cell_abstains():
    pol = ThompsonPolicy(["b"], min_count=30).fit(bucket_frame({1: (10, 5)}))
    assert pol.act(pd.DataFrame({"b": ["A"]}))[0] == ABSTAIN


def test_thompson_beats_uniform_in_seeded_simulation():
    """An online loop on five arms with known rates: Thompson earns more than uniform play."""
    rates = {0: 0.30, 1: 0.35, 2: 0.55, 3: 0.40, 4: 0.30}
    seed_rows = pd.DataFrame({"b": "A", "hour": list(rates), "picked_up": 0})
    pol = ThompsonPolicy(["b"], min_count=1, prior_strength=2.0, seed=0).fit(seed_rows)
    rng = np.random.default_rng(5)
    ctx = pd.DataFrame({"b": ["A"]})
    thompson = uniform = 0.0
    for _ in range(3000):
        a = int(pol.sample_actions(ctx, rng)[0])
        r = float(rng.random() < rates[a])
        pol.observe(("A",), a, r)
        thompson += r
        uniform += float(rng.random() < rates[int(rng.integers(5))])
    assert thompson > uniform + 100


def test_policy_is_deterministic_given_seed():
    train = bucket_frame({1: (200, 100), 2: (200, 110), 3: (200, 90)})
    ctx = pd.DataFrame({"b": ["A"] * 50})
    a = ThompsonPolicy(["b"], seed=7).fit(train).sample_actions(ctx)
    b = ThompsonPolicy(["b"], seed=7).fit(train).sample_actions(ctx)
    c = ThompsonPolicy(["b"], seed=8).fit(train).sample_actions(ctx)
    assert (a == b).all() and not (a == c).all()
    assert (
        ThompsonPolicy(["b"]).fit(train).act(ctx) == ThompsonPolicy(["b"]).fit(train).act(ctx)
    ).all()
    e1 = EpsilonGreedyPolicy(["b"], epsilon=0.3, seed=1).fit(train).sample_actions(ctx)
    e2 = EpsilonGreedyPolicy(["b"], epsilon=0.3, seed=1).fit(train).sample_actions(ctx)
    assert (e1 == e2).all()


def test_reward_must_be_binary():
    train = bucket_frame({1: (50, 25)}).assign(picked_up=0.5)
    with pytest.raises(ValueError):
        ThompsonPolicy(["b"]).fit(train)
