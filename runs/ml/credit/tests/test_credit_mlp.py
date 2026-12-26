"""The MLP row on credit: dry-run wiring, and the verdict on whether it learned."""

from __future__ import annotations

import json
import sys

import numpy as np
import pytest
from ml.selection.registry import _importable, _optional_import

from credit_summary import MLP_NOTE, learning_from_folds


def _require_mlp():
    reason = _optional_import("ml.deep.torch_mlp")
    if reason is not None:
        pytest.skip(reason)


@pytest.fixture
def tracked_outputs(credit_run):
    from runs._shared.parity import INDEX_ROOT

    def state():
        summary = credit_run.SUMMARY_PATH
        return (
            summary.read_bytes() if summary.exists() else None,
            sorted(p.name for p in INDEX_ROOT.iterdir()),
        )

    return state


def _folds(rng, probs):
    y_folds = []
    for _ in probs:
        y = np.zeros(200, dtype=int)
        y[:44] = 1
        rng.shuffle(y)
        y_folds.append(y)
    return y_folds


def _informative(y, rng):
    return np.clip(0.2 + 0.5 * y + rng.normal(0, 0.1, len(y)), 0, 1)


def test_dry_run_with_mlp_has_an_entry_with_the_note(credit_run, tracked_outputs):
    _require_mlp()
    before = tracked_outputs()
    written = credit_run.main(["--dry-run", "--models", "logistic,mlp"])
    assert tracked_outputs() == before
    summary = json.loads((written.parent / "summary.json").read_text())
    entry = next(m for m in summary["models"] if m["name"] == "mlp")
    assert "provisional" in entry["note"] and "unweighted" in entry["note"]
    assert "85%" in entry["note"]
    assert entry["note"] == MLP_NOTE
    assert entry["tuned"] is False
    assert entry["status"] in {"ok", "no_learning"}  # the synthetic frame may not be learnable
    assert len(entry["learning"]["fold_pr_auc"]) == 5
    assert len(entry["learning"]["fold_prob_std"]) == 5
    assert "calibration" in entry


def test_default_dry_run_has_no_mlp_entry(credit_run):
    written = credit_run.main(["--dry-run"])
    summary = json.loads((written.parent / "summary.json").read_text())
    assert [m["name"] for m in summary["models"]] == ["logistic"]


def test_with_torch_hidden_the_mlp_is_a_skip_in_the_summary(credit_run, monkeypatch):
    monkeypatch.setitem(sys.modules, "torch", None)
    for name in ("ml.deep.torch_mlp", "ml.deep"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    _importable.cache_clear()
    try:
        written = credit_run.main(["--dry-run", "--models", "logistic,mlp"])
        summary = json.loads((written.parent / "summary.json").read_text())
    finally:
        _importable.cache_clear()
    assert all(m["name"] != "mlp" for m in summary["models"])
    assert summary["skipped"]["mlp"] == "skipped: torch not installed"


def test_the_real_run_list_ends_with_mlp_and_keeps_the_others_in_order(credit_run):
    assert credit_run.MODELS == ["logistic", "random_forest", "catboost", "mlp"]


def test_constant_predictor_is_reported_as_no_learning():
    rng = np.random.default_rng(0)
    y_folds = _folds(rng, range(5))
    prevalence = float(np.concatenate(y_folds).mean())
    learning = learning_from_folds(list(y_folds), [np.full(len(y), prevalence) for y in y_folds])
    assert learning["status"] == "no_learning"
    assert learning["failing_folds"] == [1, 2, 3, 4, 5]


def test_learning_fields_are_in_the_mlp_entry():
    rng = np.random.default_rng(1)
    y_folds = _folds(rng, range(5))
    probs = [_informative(y, rng) for y in y_folds]
    learning = learning_from_folds(
        y_folds,
        probs,
        diagnostic={
            "best_epoch": 60,
            "epochs_run": 60,
            "first_val_loss": 0.6,
            "last_val_loss": 0.4,
        },
        max_epochs=60,
    )
    assert learning["status"] == "ok"
    for key in (
        "fold_pr_auc",
        "fold_prob_std",
        "oof_pr_auc",
        "oof_prob_std",
        "constant_pr_auc",
        "diagnostic_best_epoch",
        "diagnostic_epochs_run",
        "diagnostic_first_val_loss",
        "diagnostic_last_val_loss",
    ):
        assert key in learning
    assert "stopped_at_cap: not converged" in learning["labels"]


def test_one_dead_fold_fails_the_row():
    rng = np.random.default_rng(2)
    y_folds = _folds(rng, range(5))
    probs = [_informative(y, rng) for y in y_folds]
    probs[1] = np.full(len(y_folds[1]), y_folds[1].mean())  # fold 2 returns the prevalence
    learning = learning_from_folds(y_folds, probs)
    assert learning["status"] == "no_learning"
    assert learning["failing_folds"] == [2]


def test_falling_loss_with_constant_output_is_no_learning():
    rng = np.random.default_rng(3)
    y_folds = _folds(rng, range(5))
    probs = [np.full(len(y), 0.22) for y in y_folds]
    learning = learning_from_folds(
        y_folds,
        probs,
        diagnostic={"best_epoch": 9, "epochs_run": 14, "first_val_loss": 0.9, "last_val_loss": 0.5},
        max_epochs=60,
    )
    assert learning["diagnostic_last_val_loss"] < learning["diagnostic_first_val_loss"]
    assert learning["status"] == "no_learning"
