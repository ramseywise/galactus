"""Paired bootstrap, learning check, import classification, run-record validator."""

from __future__ import annotations

import copy

import numpy as np
import pytest

from ml.text.compare import (
    Deadline,
    check_learning,
    classify_import,
    paired_bootstrap,
    validate_summary,
)


def test_bootstrap_perfect_vs_constant_excludes_zero():
    rng = np.random.default_rng(0)
    y = rng.integers(0, 3, 300)
    out = paired_bootstrap(y, {"good": y.copy(), "const": np.zeros_like(y)}, 3, n_boot=200)
    d = out["differences"]["good__minus__const"]
    assert d["ci_low"] > 0 and d["p_better"] > 0.99


def test_bootstrap_identical_predictors_have_zero_difference():
    rng = np.random.default_rng(1)
    y = rng.integers(0, 3, 200)
    p = rng.integers(0, 3, 200)
    out = paired_bootstrap(y, {"a": p, "b": p.copy()}, 3, n_boot=100)
    d = out["differences"]["a__minus__b"]
    assert (d["ci_low"], d["ci_high"]) == (0.0, 0.0)
    m = out["models"]["a"]
    assert m["ci_low"] <= m["macro_f1"] <= m["ci_high"]


def test_constant_predictions_are_no_learning():
    y = np.repeat(np.arange(20), 10)
    r = check_learning(y, np.zeros_like(y), 20)
    assert not r["passed"] and r["n_pred_classes"] == 1


def test_uniform_random_predictor_is_no_learning():
    rng = np.random.default_rng(3)
    y = np.repeat(np.arange(20), 50)
    r = check_learning(y, rng.integers(0, 20, len(y)), 20)
    assert not r["passed"] and r["floor"] >= 0.15


def test_real_predictions_pass_learning():
    y = np.repeat(np.arange(4), 25)
    assert check_learning(y, y.copy(), 4, 1.2, 0.3)["passed"]


def test_classify_import_distinguishes_absent_from_broken():
    def absent():
        raise ModuleNotFoundError("no torch", name="torch")

    def other_missing():
        raise ModuleNotFoundError("no foo", name="foo")

    def broken():
        raise RuntimeError("bad install")

    assert classify_import(lambda: None) == ("ok", None)
    assert classify_import(absent) == ("skipped", "torch not installed")
    assert classify_import(other_missing)[0] == "error"


def test_import_that_raises_runtime_error_is_recorded_as_error():
    def broken():
        raise RuntimeError("bad install")

    status, reason = classify_import(broken)
    assert status == "error" and "RuntimeError" in reason


def test_deadline_counts_down():
    assert not Deadline(1.0).expired()
    assert Deadline(0.0).expired() and Deadline(0.0).remaining() == 0.0


def _good():
    learning = {
        "n_pred_classes": 3,
        "macro_f1": 0.9,
        "majority_f1": 0.1,
        "floor": 0.4,
        "passed": True,
    }
    return {
        "data": {"n_test": 100},
        "models": {
            "tfidf": {
                "status": "ok",
                "macro_f1": 0.7,
                "ci_low": 0.6,
                "ci_high": 0.8,
                "n_test": 100,
                "n_train": 500,
            },
            "encoder_float": {
                "status": "ok",
                "macro_f1": 0.8,
                "ci_low": 0.7,
                "ci_high": 0.9,
                "n_test": 100,
                "n_train": 500,
                "stopped_by_budget": False,
                "learning": learning,
            },
        },
    }


def test_valid_summary_passes():
    validate_summary(_good())


def test_errored_record_with_score_raises():
    s = _good()
    s["models"]["encoder_float"] = {"status": "error", "macro_f1": 0.0, "reason": "boom"}
    with pytest.raises(ValueError):
        validate_summary(s)


def test_skipped_without_reason_raises():
    s = _good()
    s["models"]["encoder_float"] = {"status": "skipped", "macro_f1": None, "reason": ""}
    with pytest.raises(ValueError):
        validate_summary(s)


def test_skipped_with_reason_is_valid():
    s = _good()
    s["models"]["encoder_float"] = {
        "status": "skipped",
        "macro_f1": None,
        "reason": "torch not installed",
    }
    validate_summary(s)


def test_interval_not_containing_score_raises():
    s = _good()
    s["models"]["tfidf"]["ci_low"] = 0.75
    with pytest.raises(ValueError):
        validate_summary(s)


def test_mismatched_n_test_raises():
    s = _good()
    s["models"]["tfidf"]["n_test"] = 99
    with pytest.raises(ValueError):
        validate_summary(s)


def test_validator_rejects_ok_with_budget_stop():
    s = _good()
    s["models"]["encoder_float"]["stopped_by_budget"] = True
    with pytest.raises(ValueError, match="budget"):
        validate_summary(s)


def test_stopped_by_budget_must_be_a_bool():
    s = _good()
    del s["models"]["encoder_float"]["stopped_by_budget"]
    with pytest.raises(ValueError):
        validate_summary(s)


def test_validator_rejects_ok_without_learning_fields():
    s = _good()
    del s["models"]["encoder_float"]["learning"]
    with pytest.raises(ValueError, match="learning"):
        validate_summary(s)


def test_budget_stopped_status_carries_no_score():
    s = _good()
    s["models"]["encoder_float"] = {
        "status": "budget_stopped",
        "macro_f1": None,
        "reason": "budget",
    }
    validate_summary(s)
    s2 = copy.deepcopy(s)
    s2["models"]["encoder_float"]["macro_f1"] = 0.5
    with pytest.raises(ValueError):
        validate_summary(s2)


def test_unequal_train_rows_raise():
    s = _good()
    s["models"]["tfidf"]["n_train"] = 400
    with pytest.raises(ValueError, match="same number"):
        validate_summary(s)


def _with_neural(**over):
    s = _good()
    rec = {
        **s["models"]["tfidf"],
        "stopped_by_budget": False,
        "seed_spread": {"n": 3, "mean": 0.7, "min": 0.65, "max": 0.75},
    }
    rec.update(over)
    s["models"]["neural_bag"] = rec
    return s


def test_neural_record_with_seed_spread_passes():
    validate_summary(_with_neural())


def test_neural_record_missing_seed_spread_raises():
    s = _with_neural()
    del s["models"]["neural_bag"]["seed_spread"]
    with pytest.raises(ValueError, match="seed_spread"):
        validate_summary(s)


def test_neural_seed_spread_out_of_order_raises():
    with pytest.raises(ValueError, match="min <= mean <= max"):
        validate_summary(_with_neural(seed_spread={"n": 3, "mean": 0.9, "min": 0.65, "max": 0.75}))
