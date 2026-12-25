"""Support check, propensity table and the logger-dependency gap (synthetic data only).

Every guard here has a test that asserts it refuses; a check whose failure path is never
run reads as a comment.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from ml.policy import (
    ABSTAIN,
    MIN_PROP,
    W_MAX,
    PropensityLeakError,
    PropensityTable,
    assert_fit_disjoint,
    check_support,
    conditional_gap,
    select_extra_keys,
)
from ml.policy.synthetic import BASE, STATES, WINDOW_LEN, make_log, window_start


def best_hours(frame: pd.DataFrame) -> np.ndarray:
    """Per state, the hour with the best base reward (for the 'lo' band)."""
    return np.array(
        [window_start(s) + int(np.argmax(BASE[STATES.index(s)])) for s in frame["state"]]
    )


@pytest.fixture(scope="module")
def log():
    return make_log(n_users=400, per_user=8, seed=1)


@pytest.fixture(scope="module")
def table(log):
    return PropensityTable.fit(log.frame, keys=("state", "hour"))


def test_support_ok_has_empty_reason(log, table):
    s = check_support(table, log.frame, best_hours(log.frame))
    assert s.ok and s.reason == "" and s.n_unsupported == 0


def test_support_fails_closed_on_zero_propensity(log, table):
    # hour 17 is in S2's window; hour 0 is in S0's, so S1 users have no logged support at hour 0
    actions = best_hours(log.frame)
    s1 = (log.frame["state"] == "S1").to_numpy()
    actions[s1] = 0
    s = check_support(table, log.frame, actions)
    assert not s.ok and s.reason != ""
    assert s.n_unsupported == int(s1.sum())


def test_support_fails_closed_on_unseen_state(log, table):
    frame = log.frame.copy()
    actions = best_hours(frame)
    frame.loc[frame.index[:5], "state"] = "ZZ"
    s = check_support(table, frame, actions)
    assert not s.ok and "unseen" in s.reason and s.n_unsupported >= 5


@pytest.mark.parametrize("case", ["empty", "nan_action", "nan_context", "length", "all_abstain"])
def test_support_fails_closed_on_empty_or_nan_input(log, table, case):
    frame = log.frame.iloc[:50].copy()
    actions = best_hours(frame).astype(float)
    kw = {}
    if case == "empty":
        frame, actions = frame.iloc[:0], actions[:0]
    elif case == "nan_action":
        actions[3] = np.nan
    elif case == "nan_context":
        frame.iloc[2, frame.columns.get_loc("state")] = np.nan
        kw = {"context_cols": ("state",)}
    elif case == "length":
        actions = actions[:10]
    elif case == "all_abstain":
        actions[:] = ABSTAIN
    s = check_support(table, frame, actions, **kw)
    assert not s.ok and s.reason != ""


def test_support_checks_every_context_not_only_matches(log, table):
    """One unsupported context among thousands of supported ones refuses the whole result,
    even where the policy and the log disagree on that row."""
    actions = best_hours(log.frame)
    idx = 7
    actions[idx] = 23  # outside every window
    assert log.frame["hour"].iloc[idx] != 23
    s = check_support(table, log.frame, actions)
    assert not s.ok and s.n_unsupported == 1


def test_abstained_contexts_are_excluded_not_unsupported(log, table):
    actions = best_hours(log.frame)
    actions[:10] = ABSTAIN
    assert check_support(table, log.frame, actions).ok


def test_thin_cell_below_min_count_is_unsupported(log):
    thin = PropensityTable.fit(log.frame.iloc[:60], keys=("state", "hour"))
    frame = log.frame.iloc[:60]
    s = check_support(thin, frame, frame["hour"].to_numpy(), min_prop=0.0, min_count=30)
    assert not s.ok and "fewer than 30" in s.reason


def test_propensity_below_one_over_w_max_is_unsupported():
    """A cell at share 0.02 is unsupported at the default clip level."""
    shares = (0.30, 0.25, 0.20, 0.15, 0.08, 0.02)
    lg = make_log(n_users=600, per_user=10, seed=3, shares=shares)
    tab = PropensityTable.fit(lg.frame, keys=("state", "hour"))
    actions = np.array([window_start(s) + 5 for s in lg.frame["state"]])  # the 0.02 position
    s = check_support(tab, lg.frame, actions, min_prop=MIN_PROP, min_count=1)
    assert not s.ok and "below" in s.reason
    assert pytest.approx(1.0 / W_MAX) == MIN_PROP


def test_fit_and_eval_overlap_raises():
    with pytest.raises(PropensityLeakError):
        assert_fit_disjoint([1, 2, 3], [3, 4])
    assert_fit_disjoint([1, 2], [3, 4])  # disjoint passes


def test_table_recovers_logger_shares_within_tolerance(log, table):
    cells = table.cells[table.cells["state"] == "S0"].sort_values("hour")
    truth = np.array([0.25, 0.22, 0.18, 0.15, 0.12, 0.08])
    assert len(cells) == WINDOW_LEN
    assert np.abs(cells["propensity"].to_numpy() - truth).max() < 0.02


def test_lookup_is_nan_for_a_missing_cell(table):
    probe = pd.DataFrame({"state": ["S0"], "hour": [23]})
    prop, count = table.lookup(probe)
    assert np.isnan(prop[0]) and np.isnan(count[0])


# --- the logger's dependency on more than the table's keys ---------------------------


def test_conditional_gap_finds_a_planted_dependency():
    lg = make_log(n_users=500, per_user=10, seed=5, second_key=True)
    gap = conditional_gap(lg.frame, ("state", "hour"), "band", min_rows=30)
    assert gap.checked and gap.add_key and gap.max_abs > 0.05


def test_conditional_gap_is_quiet_when_the_logger_ignores_the_column():
    lg = make_log(n_users=2000, per_user=10, seed=5, second_key=False)
    gap = conditional_gap(lg.frame, ("state", "hour"), "band", min_rows=30)
    assert gap.checked and not gap.add_key


def test_gap_runs_on_every_context_column():
    lg = make_log(n_users=300, per_user=8, seed=6, second_key=True)
    frame = lg.frame.assign(
        weekday=lg.frame["t"] % 7, note=[f"id{i}" for i in range(len(lg.frame))]
    )
    added, gaps = select_extra_keys(
        frame, ("state", "hour"), ["band", "weekday", "note", "missing_col"]
    )
    assert [g.column for g in gaps] == [
        "band",
        "weekday",
        "note",
        "missing_col",
    ]  # every column listed
    assert "band" in added
    unchecked = {g.column: g.reason for g in gaps if not g.checked}
    assert set(unchecked) == {"note", "missing_col"} and all(unchecked.values())


def test_relative_rule_has_no_absolute_floor():
    """A 0.9-point gap on a 5% cell share is an 18% weight error, so the column is added."""
    rows = []
    # one context (state A); action share of hour 1 is 5.4% in level x, 4.5% in level y
    for level, share in (("x", 0.054), ("y", 0.045)):
        n = 2000
        k = round(n * share)
        rows += [{"state": "A", "lvl": level, "hour": 1}] * k + [
            {"state": "A", "lvl": level, "hour": 2}
        ] * (n - k)
    gap = conditional_gap(pd.DataFrame(rows), ("state", "hour"), "lvl", min_rows=30)
    assert gap.max_abs < 0.01  # under any one-point absolute floor
    assert gap.add_key and gap.max_rel > 0.10
