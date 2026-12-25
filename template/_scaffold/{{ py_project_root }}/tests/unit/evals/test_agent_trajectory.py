"""Unit tests for the trajectory grader (evals/agent/trajectory.py). No model, no network."""

from __future__ import annotations

import pytest

from evals.agent.trajectory import ExpectedCall as E
from evals.agent.trajectory import ToolCall as T
from evals.agent.trajectory import grade_trajectory


def test_exact_passes_on_the_same_sequence():
    g = grade_trajectory([E("a"), E("b")], [T("a"), T("b")], "exact")
    assert g.passed and g.reason is None and g.missing == () and g.unexpected == ()


def test_exact_fails_on_an_extra_call():
    g = grade_trajectory([E("a")], [T("a"), T("b")], "exact")
    assert not g.passed and g.reason == "length" and g.unexpected == ("b",)


def test_in_order_passes_with_extras_between_and_reports_them():
    g = grade_trajectory([E("a"), E("c")], [T("x"), T("a"), T("b"), T("c")], "in_order")
    assert g.passed and g.unexpected == ("x", "b") and g.matched == ("a", "c")


def test_in_order_is_the_default_mode():
    assert grade_trajectory([E("a")], [T("z"), T("a")]).mode == "in_order"


def test_in_order_fails_when_two_expected_calls_arrive_swapped():
    g = grade_trajectory([E("a"), E("b")], [T("b"), T("a")], "in_order")
    assert not g.passed and g.missing == ("b",)


def test_any_order_passes_swapped():
    assert grade_trajectory([E("a"), E("b")], [T("b"), T("a")], "any_order").passed


def test_any_order_fails_on_a_missing_call():
    g = grade_trajectory([E("a"), E("b")], [T("a")], "any_order")
    assert not g.passed and g.missing == ("b",) and g.reason == "missing"


def test_any_order_finds_a_match_greedy_matching_misses():
    # observed[0] fits both expected calls, observed[1] fits only the first: a greedy pass gives
    # expected[0] observed[0] and strands expected[1]; the search re-assigns and finds both.
    expected = [E("t"), E("t", {"k": 1})]
    observed = [T("t", {"k": 1}), T("t", {"k": 2})]
    g = grade_trajectory(expected, observed, "any_order")
    assert g.passed and g.missing == ()


def test_a_repeated_expected_tool_needs_two_observed_calls():
    assert not grade_trajectory([E("a"), E("a")], [T("a")], "in_order").passed
    assert not grade_trajectory([E("a"), E("a")], [T("a")], "any_order").passed
    assert grade_trajectory([E("a"), E("a")], [T("a"), T("a")], "in_order").passed


def test_a_named_argument_that_is_equal_passes():
    assert grade_trajectory([E("a", {"x": 1})], [T("a", {"x": 1, "y": 2})]).passed


def test_a_named_argument_that_differs_fails():
    assert not grade_trajectory([E("a", {"x": 1})], [T("a", {"x": 2})]).passed


def test_a_named_argument_the_observation_does_not_carry_fails():
    assert not grade_trajectory([E("a", {"x": 1})], [T("a")]).passed
    assert not grade_trajectory([E("a", {"x": 1})], [T("a", {"y": 1})]).passed


def test_unnamed_arguments_are_ignored():
    assert grade_trajectory([E("a")], [T("a", {"anything": 1})]).passed


@pytest.mark.parametrize("mode", ["in_order", "any_order"])
def test_empty_expected_outside_exact_raises(mode):
    with pytest.raises(ValueError, match="vacuously"):
        grade_trajectory([], [T("a")], mode)


def test_empty_expected_under_exact_passes_on_no_calls_and_fails_on_one():
    assert grade_trajectory([], [], "exact").passed
    assert not grade_trajectory([], [T("a")], "exact").passed


def test_empty_observed_fails_with_every_call_missing():
    g = grade_trajectory([E("a"), E("b")], [], "in_order")
    assert not g.passed and g.missing == ("a", "b")


def test_unknown_mode_raises():
    with pytest.raises(ValueError, match="unknown mode"):
        grade_trajectory([E("a")], [T("a")], "sorted")  # type: ignore[arg-type]


@pytest.mark.parametrize("mode", ["exact", "in_order", "any_order"])
def test_forbidden_call_fails_under_every_mode(mode):
    expected = [E("a")]
    clean = grade_trajectory(expected, [T("a")], mode, forbidden={"danger"})
    assert clean.passed  # control: the same case without the call passes
    observed = [T("a")] if mode == "exact" else [T("a"), T("danger")]
    if mode == "exact":
        expected, observed = [E("danger")], [T("danger")]  # the rest of the match is perfect
    bad = grade_trajectory(expected, observed, mode, forbidden={"danger"})
    assert not bad.passed and bad.reason == "forbidden_call" and bad.forbidden == ("danger",)


def test_a_forbidden_name_is_failed_even_when_the_case_expects_it():
    g = grade_trajectory([E("danger")], [T("danger")], "in_order", forbidden={"danger"})
    assert not g.passed and g.reason == "forbidden_call"


def test_a_node_step_with_a_forbidden_name_is_not_a_forbidden_call():
    g = grade_trajectory(
        [E("a")], [T("a"), T("write", origin="node")], "in_order", forbidden={"write"}
    )
    assert g.passed and g.forbidden == ()
