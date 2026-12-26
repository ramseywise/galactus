"""Off-policy estimators on a synthetic log whose true policy value is exact.

Synthetic only: no real log enters a test. Intervals are seeded; the coverage bound is
loose on purpose (at least 90% for a nominal 95%) and stated in the test.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from ml.policy import (
    ABSTAIN,
    NotApplicable,
    PropensityTable,
    estimate_value,
    paired_difference,
    verdict,
)
from ml.policy.bootstrap import interval_with_failures
from ml.policy.estimators import ClipInvariantError
from ml.policy.synthetic import (
    KnownLogger,
    make_log,
    payoff_row,
    window_start,
)

SKEWED = (0.40, 0.22, 0.12, 0.10, 0.09, 0.07)


def best_hour_policy(second_key: bool = False):
    def policy(frame: pd.DataFrame) -> np.ndarray:
        out = []
        for s, b in zip(frame["state"], frame["band"], strict=False):
            out.append(window_start(s) + int(np.argmax(payoff_row(s, b, second_key))))
        return np.array(out)

    return policy


def fixed_position_policy(pos: int):
    return lambda frame: np.array([window_start(s) + pos for s in frame["state"]])


def run(method, log, policy, prop, **kw):
    kw.setdefault("n_boot", 300)
    kw.setdefault("seed", 11)
    return estimate_value(log.frame, policy(log.frame), prop, method=method, **kw)


def dr_model(log):
    """A reward model that is the exact expected reward (an unbiased direct method)."""
    return lambda frame, acts: log.expected_value_of(frame, acts)


@pytest.fixture(scope="module")
def log():
    return make_log(n_users=600, per_user=10, seed=21, user_effect=0.1)


@pytest.mark.parametrize("method", ["ips", "snips", "dr"])
def test_ips_snips_dr_recover_true_value_known_propensities(log, method):
    policy = best_hour_policy()
    truth = log.true_value(log.frame, policy)
    res = run(method, log, policy, KnownLogger(), outcome_model=dr_model(log))
    assert not isinstance(res, NotApplicable)
    assert res.ci_low <= truth <= res.ci_high, (method, truth, res.line())


def test_interval_coverage_over_replicates():
    """200 seeded replicate logs: the known-propensity SNIPS interval covers the exact value
    in at least 90% of them for a nominal 95%. The bound is loose on purpose."""
    policy = best_hour_policy()
    covered = 0
    for seed in range(200):
        lg = make_log(n_users=150, per_user=6, seed=1000 + seed)
        res = estimate_value(
            lg.frame, policy(lg.frame), KnownLogger(), method="snips", n_boot=100, seed=seed
        )
        assert not isinstance(res, NotApplicable)
        covered += res.ci_low <= lg.true_value(lg.frame, policy) <= res.ci_high
    assert covered / 200 >= 0.90


def test_estimated_propensities_fitted_on_disjoint_window_recover_value():
    lg = make_log(n_users=800, per_user=10, seed=31)
    train, test = lg.frame[lg.frame["t"] < 5], lg.frame[lg.frame["t"] >= 5]
    table = PropensityTable.fit(train, keys=("state", "hour"))
    policy = best_hour_policy()
    res = estimate_value(test, policy(test), table, method="snips", n_boot=300, seed=2)
    assert not isinstance(res, NotApplicable)
    assert res.ci_low <= lg.true_value(test, policy) <= res.ci_high


def test_cluster_interval_wider_than_iid_when_users_correlated():
    lg = make_log(n_users=200, per_user=20, seed=41, user_effect=0.4)
    policy = best_hour_policy()
    cluster = run("snips", lg, policy, KnownLogger(), n_boot=400)
    # iid bootstrap: every row its own user
    iid_frame = lg.frame.assign(user_id=np.arange(len(lg.frame)))
    iid = estimate_value(
        iid_frame, policy(iid_frame), KnownLogger(), method="snips", n_boot=400, seed=11
    )
    assert (cluster.ci_high - cluster.ci_low) > 1.15 * (iid.ci_high - iid.ci_low)


def test_weights_clipped_and_clip_share_reported(log):
    """With the support floor lowered on purpose, weights above w_max are clipped and reported,
    and a clipped result is not reliable."""
    shares = (0.40, 0.30, 0.20, 0.07, 0.02, 0.01)
    lg = make_log(n_users=600, per_user=10, seed=7, shares=shares)
    policy = fixed_position_policy(5)  # rare hour, propensity 0.01
    res = estimate_value(
        lg.frame,
        policy(lg.frame),
        KnownLogger(shares=shares),
        method="ips",
        w_max=20,
        min_prop=0.0,
        n_boot=100,
        seed=1,
    )
    assert not isinstance(res, NotApplicable)
    assert res.clip_share == pytest.approx(1.0) and res.max_weight == pytest.approx(20.0)
    assert not res.reliable


def test_clip_share_over_limit_marks_unreliable():
    shares = (0.40, 0.30, 0.20, 0.07, 0.02, 0.01)
    lg = make_log(n_users=600, per_user=10, seed=8, shares=shares)
    res = estimate_value(
        lg.frame,
        fixed_position_policy(4)(lg.frame),
        KnownLogger(shares=shares),
        method="snips",
        min_prop=0.0,
        n_boot=50,
        seed=1,
    )
    assert res.clip_share > 0.01 and not res.reliable


def test_clipping_never_binds_on_a_default_supported_result(log):
    res = run("snips", log, best_hour_policy(), KnownLogger())
    assert res.clip_share == 0.0


def test_clip_invariant_raises_if_it_ever_breaks(log):
    """A propensity source that lies (reports a propensity above the floor on the support
    check and a smaller one at scoring) trips the invariant instead of returning a clean value."""

    class Liar(KnownLogger):
        calls = 0

        def lookup(self, frame, actions=None):
            p, c = super().lookup(frame, actions)
            Liar.calls += 1
            return (p, c) if Liar.calls == 1 else (p * 0.01, c)

    with pytest.raises(ClipInvariantError):
        estimate_value(log.frame, best_hour_policy()(log.frame), Liar(), method="snips", n_boot=10)


def test_clipped_estimate_misses_truth_and_is_flagged():
    """A cell at propensity 0.02: the default refuses it; forced through, the clipped number
    misses the exact value and is marked unreliable. Never a clean value."""
    shares = (0.30, 0.25, 0.20, 0.15, 0.08, 0.02)
    lg = make_log(n_users=1500, per_user=10, seed=9, shares=shares, user_effect=0.05)
    policy = fixed_position_policy(5)
    truth = lg.true_value(lg.frame, policy)
    refused = estimate_value(
        lg.frame, policy(lg.frame), KnownLogger(shares=shares), method="ips", n_boot=50
    )
    assert isinstance(refused, NotApplicable)
    forced = estimate_value(
        lg.frame,
        policy(lg.frame),
        KnownLogger(shares=shares),
        method="ips",
        min_prop=0.0,
        n_boot=200,
        seed=3,
    )
    assert not forced.reliable
    assert abs(forced.value - truth) > 0.05


def test_snips_stays_in_reward_range(log):
    res = run("snips", log, best_hour_policy(), KnownLogger())
    assert 0.0 <= res.value <= 1.0 and res.ci_low >= 0.0 and res.ci_high <= 1.0


def test_ess_floor_marks_unreliable(log):
    small = log.frame.iloc[:300]
    res = estimate_value(
        small, best_hour_policy()(small), KnownLogger(), method="snips", n_boot=50, seed=1
    )
    assert not isinstance(res, NotApplicable)
    assert res.ess < 100 and not res.reliable
    assert "UNRELIABLE" in res.line()


def test_unsupported_policy_returns_not_applicable_not_zero(log):
    res = run("snips", log, lambda f: np.full(len(f), 23), KnownLogger())
    assert isinstance(res, NotApplicable) and res.reason


def test_no_matching_rows_is_not_applicable_not_zero():
    """Support holds everywhere, but the policy never agrees with the log: no value, not 0.0."""
    lg = make_log(n_users=50, per_user=2, seed=2)
    frame = lg.frame.copy()
    frame["hour"] = frame["state"].map(lambda s: window_start(s))  # the log always chose position 0
    policy = fixed_position_policy(1)
    res = estimate_value(frame, policy(frame), KnownLogger(), method="ips", n_boot=10)
    assert isinstance(res, NotApplicable) and "no matching rows" in res.reason


def test_abstained_contexts_are_excluded_and_counted(log):
    acts = best_hour_policy()(log.frame)
    acts[: len(acts) // 2] = ABSTAIN
    res = estimate_value(log.frame, acts, KnownLogger(), method="snips", n_boot=100, seed=1)
    assert not isinstance(res, NotApplicable)
    assert res.acted_share == pytest.approx(0.5, abs=0.01) and "acted" in res.line()


def test_paired_difference_uses_same_resamples(log):
    best = run("snips", log, best_hour_policy(), KnownLogger())
    same = run("snips", log, best_hour_policy(), KnownLogger())
    d = paired_difference(best, same)
    assert d.ci_low == 0.0 == d.ci_high and not d.better  # identical policies, identical resamples
    worse = run("snips", log, fixed_position_policy(0), KnownLogger())
    d2 = paired_difference(best, worse)
    assert d2.diff > 0 and d2.ci_low > 0 and d2.better
    other_seed = run("snips", log, best_hour_policy(), KnownLogger(), seed=99)
    assert isinstance(paired_difference(best, other_seed), NotApplicable)


def test_dr_corrects_a_biased_outcome_model(log):
    policy = best_hour_policy()
    truth = log.true_value(log.frame, policy)
    biased = lambda frame, acts: log.expected_value_of(frame, acts) + 0.15  # noqa: E731
    dm_only = float(np.mean(biased(log.frame, policy(log.frame))))
    res = run("dr", log, policy, KnownLogger(), outcome_model=biased)
    assert abs(dm_only - truth) > 0.12
    assert abs(res.value - truth) < 0.05


# --- the logger depends on more than the table's keys --------------------------------


def test_table_missing_a_logger_key_misses_the_true_value():
    """The logger's shares and the reward both depend on `band`: a (state, hour) table is
    biased and its interval misses the exact value; the full table's covers it."""
    lg = make_log(n_users=6000, per_user=6, seed=51, second_key=True, shares=SKEWED)
    train, test = lg.frame[lg.frame["t"] < 3], lg.frame[lg.frame["t"] >= 3]
    policy = best_hour_policy(second_key=True)
    truth = lg.true_value(test, policy)
    narrow = PropensityTable.fit(train, keys=("state", "hour"))
    full = PropensityTable.fit(train, keys=("state", "band", "hour"))
    r_narrow = estimate_value(test, policy(test), narrow, method="snips", n_boot=300, seed=1)
    r_full = estimate_value(test, policy(test), full, method="snips", n_boot=300, seed=1)
    assert not (r_narrow.ci_low <= truth <= r_narrow.ci_high)
    assert r_full.ci_low <= truth <= r_full.ci_high


def test_interaction_logger_is_recovered_by_bucket_keys():
    """Same setting, stated as the bucket-key rule: keys equal to the policy's own bucket
    plus the action recover the value; (state, hour) does not."""
    lg = make_log(n_users=6000, per_user=6, seed=52, second_key=True, shares=SKEWED)
    train, test = lg.frame[lg.frame["t"] < 3], lg.frame[lg.frame["t"] >= 3]
    policy = best_hour_policy(second_key=True)
    truth = lg.true_value(test, policy)
    bucket = PropensityTable.fit(train, keys=("state", "band", "hour"))
    res = estimate_value(test, policy(test), bucket, method="snips", n_boot=300, seed=4)
    assert res.ci_low <= truth <= res.ci_high
    state_only = estimate_value(
        test,
        policy(test),
        PropensityTable.fit(train, keys=("state", "hour")),
        method="snips",
        n_boot=300,
        seed=4,
    )
    assert not (state_only.ci_low <= truth <= state_only.ci_high)


# --- bootstrap replicates that lose support (B23, B25, B26) ---------------------------


def test_failed_replicates_widen_the_interval_on_both_sides():
    vals = np.linspace(0.40, 0.60, 200)
    lo0, hi0, f0 = interval_with_failures(vals)
    with_fail = vals.copy()
    with_fail[[10, 150]] = np.nan  # 2 of 200 failed
    lo, hi, f = interval_with_failures(with_fail)
    # hand-computed: 'lower' picks sorted index floor(0.025*199)=4 of the list with -inf at the front
    expect_lo = np.sort(np.where(np.isnan(with_fail), -np.inf, with_fail))[4]
    expect_hi = np.sort(np.where(np.isnan(with_fail), np.inf, with_fail))[int(np.ceil(0.975 * 199))]
    assert f == 2 and f0 == 0
    assert lo == expect_lo and hi == expect_hi
    assert lo <= lo0 and hi >= hi0


def test_failure_share_at_the_boundary():
    vals = np.linspace(0.40, 0.60, 200)
    just_under = vals.copy()
    just_under[:4] = np.nan  # 2.0%
    lo, hi, _ = interval_with_failures(just_under)
    assert np.isfinite(lo) and np.isfinite(hi)
    at = vals.copy()
    at[:5] = np.nan  # 2.5%
    lo, hi, _ = interval_with_failures(at)
    assert not np.isfinite(lo) and not np.isfinite(hi)


def test_one_sided_failures_cannot_produce_a_better_verdict():
    """Scored replicates all above zero but 3% failed: no 'better'."""
    from ml.policy.estimators import PairedResult  # noqa: F401

    boot = np.full(200, 0.05)
    boot[:6] = np.nan  # 3%
    lo, _hi, _ = interval_with_failures(boot)
    assert not np.isfinite(lo)
    assert verdict(
        NotApplicable("interval unstable (support lost in 6 of 200 replicates)")
    ).startswith("no evidence")


def _thin_setup(extra_rows_in_cell: int):
    """Context A with two hours; hour 2 sits at exactly `n` training rows (just over the floor)."""
    rng = np.random.default_rng(0)
    users = np.arange(400)
    rows = []
    for u in users:
        rows.append(("A", 1, u, int(rng.random() < 0.5)))
    for u in users[:extra_rows_in_cell]:
        rows.append(("A", 2, u, int(rng.random() < 0.5)))
    train = pd.DataFrame(rows, columns=["state", "hour", "user_id", "picked_up"])
    ev = pd.DataFrame(
        {
            "state": "A",
            "hour": rng.choice([1, 2], size=800, p=[0.9, 0.1]),
            "user_id": rng.integers(0, 400, size=800),
        }
    )
    ev["picked_up"] = (rng.random(800) < 0.5).astype(int)
    return train, ev


def test_replicate_losing_support_is_counted_as_failed():
    train, ev = _thin_setup(31)
    table = PropensityTable.fit(train, keys=("state", "hour"))
    pol = np.full(len(ev), 2)
    res = estimate_value(ev, pol, table, method="snips", train=train, n_boot=200, seed=5, w_max=20)
    # a cell at 31 rows: many resamples fall under 30, so either failures are counted or the
    # interval is refused; neither path silently drops them
    if isinstance(res, NotApplicable):
        assert "support lost" in res.reason
    else:
        assert res.n_failed > 0 and res.n_boot == 200


def test_many_failed_replicates_give_no_verdict():
    train, ev = _thin_setup(31)
    table = PropensityTable.fit(train, keys=("state", "hour"))
    res = estimate_value(
        ev, np.full(len(ev), 2), table, method="snips", train=train, n_boot=200, seed=5
    )
    assert isinstance(res, NotApplicable) and "interval unstable" in res.reason
    assert verdict(res).startswith("no evidence")


def test_failed_replicates_are_never_redrawn():
    train, ev = _thin_setup(31)
    table = PropensityTable.fit(train, keys=("state", "hour"))
    res = estimate_value(
        ev, np.full(len(ev), 2), table, method="snips", train=train, n_boot=60, seed=5
    )
    # NotApplicable carries no count, so use a policy on the well-sampled hour and check N
    ok = estimate_value(
        ev, np.full(len(ev), 1), table, method="snips", train=train, n_boot=60, seed=5
    )
    assert not isinstance(ok, NotApplicable) and ok.n_boot == 60 and len(ok.boot_values) == 60
    assert isinstance(res, NotApplicable)


def test_refit_interval_is_not_narrower_than_fixed_table_interval():
    shares = (0.20, 0.20, 0.18, 0.16, 0.14, 0.12)
    lg = make_log(n_users=1500, per_user=8, seed=61, shares=shares)
    train, test = lg.frame[lg.frame["t"] < 1], lg.frame[lg.frame["t"] >= 1]
    table = PropensityTable.fit(train, keys=("state", "hour"))
    policy = best_hour_policy()
    fixed = estimate_value(test, policy(test), table, method="snips", n_boot=400, seed=7)
    refit = estimate_value(
        test, policy(test), table, method="snips", train=train, n_boot=400, seed=7
    )
    assert not isinstance(refit, NotApplicable)
    assert (refit.ci_high - refit.ci_low) >= 0.99 * (
        fixed.ci_high - fixed.ci_low
    )  # 1% slack for resampling noise


def test_thin_support_gives_no_verdict(log):
    a = run("snips", log, best_hour_policy(), KnownLogger())
    b = run("snips", log, fixed_position_policy(0), KnownLogger())
    assert verdict(paired_difference(a, b), scoreable_share=0.1) == "no evidence: support too thin"
    assert verdict(paired_difference(a, b), scoreable_share=0.9) == "better"


def test_every_method_refuses_when_support_fails(log):
    """No code path returns a numeric value when support fails."""
    for method in ("ips", "snips", "dr"):
        res = run(
            method, log, lambda f: np.full(len(f), 23), KnownLogger(), outcome_model=dr_model(log)
        )
        assert isinstance(res, NotApplicable)


def test_fit_frame_overlap_with_the_evaluation_frame_raises():
    from ml.policy import PropensityLeakError

    lg = make_log(n_users=200, per_user=10, seed=31)
    train, test = lg.frame[lg.frame["t"] < 5], lg.frame[lg.frame["t"] >= 5]
    table = PropensityTable.fit(train, keys=("state", "hour"))
    policy = best_hour_policy()
    ok = estimate_value(test, policy(test), table, method="snips", n_boot=20, fit_frame=train)
    assert ok is not None  # disjoint fit rows pass the check
    with pytest.raises(PropensityLeakError):
        estimate_value(
            lg.frame, policy(lg.frame), table, method="snips", n_boot=20, fit_frame=train
        )
