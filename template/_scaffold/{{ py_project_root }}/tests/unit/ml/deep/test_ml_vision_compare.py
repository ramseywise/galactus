"""The 3-seed vision comparison: shape, leakage guards, status handling, report rendering."""

from __future__ import annotations

import pytest
import torch
from sklearn.linear_model import LogisticRegression
from sklearn.neighbors import KNeighborsClassifier

from ml.deep import vision_compare as vc

TINY = {"n_train": 80, "n_test": 40, "cnn_kwargs": {"epochs": 1, "max_seconds": 60.0}}


def _row(arm, seed, f1, status="ok", reason=None):
    return {
        "arm": arm,
        "seed": seed,
        "status": status,
        "reason": reason,
        "macro_f1": f1,
        "fit_seconds": 1.0,
        "p50_ms": 1.0,
        "p95_ms": 2.0,
        "state_bytes": 1024,
    }


def _result(rows):
    return {
        "seeds": [0, 1, 2],
        "n_train": 1,
        "n_test": 1,
        "threads": 1,
        "difficulty": "d",
        "rows": rows,
        "floor": {0: 0.1, 1: 0.1, 2: 0.1},
    }


def _rows(scores, status_override=None):
    rows = []
    for arm, vals in scores.items():
        for s, v in enumerate(vals):
            rows.append(_row(arm, s, v))
    for r in rows:
        if status_override and (r["arm"], r["seed"]) == status_override[0]:
            r["status"], r["reason"] = status_override[1], "x"
    return rows


def test_result_keys_and_shape():
    res = vc.compare_vision(seeds=(0, 1), **TINY)
    assert set(res) >= {"seeds", "rows", "floor", "threads", "difficulty", "elapsed_seconds"}
    assert len(res["rows"]) == 2 * len(vc.ARMS)
    assert {r["arm"] for r in res["rows"]} == set(vc.ARMS)
    for r in res["rows"]:
        assert r["status"] in {"ok", "budget_stopped", "errored"}
        assert 0.0 <= r["macro_f1"] <= 1.0 and r["p95_ms"] >= r["p50_ms"]
    assert res["threads"] == 1


def test_compare_restores_thread_count():
    before = torch.get_num_threads()
    vc.compare_vision(seeds=(0,), **TINY)
    assert torch.get_num_threads() == before


def test_shared_split_seed_makes_compare_raise():
    with pytest.raises(ValueError, match="share"):
        vc.compare_vision(
            seeds=(0,),
            seed_fn=lambda b: (b, b + 1, b),
            n_train=60,
            n_test=60,
            cnn_kwargs={"epochs": 1},
        )


def test_no_fit_sees_test_rows(monkeypatch):
    sizes = []
    for cls in (LogisticRegression, KNeighborsClassifier):
        real = cls.fit

        def spy(self, X, y, _real=real):
            sizes.append(len(X))
            return _real(self, X, y)

        monkeypatch.setattr(cls, "fit", spy)
    vc.compare_vision(seeds=(0,), **TINY)
    assert sizes and set(sizes) == {80}  # train rows only, never n_train + n_test


def test_total_budget_raises_with_completed_seeds():
    with pytest.raises(TimeoutError, match="seeds completed"):
        vc.compare_vision(seeds=(0, 1), total_seconds=0.0, **TINY)


def test_errored_arm_is_recorded_not_raised(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("kaput")

    monkeypatch.setattr(vc, "hog_features", boom)
    res = vc.compare_vision(seeds=(0,), **TINY)
    hog = next(r for r in res["rows"] if r["arm"] == "hog_lr")
    assert hog["status"] == "errored" and "kaput" in hog["reason"]


def test_budget_stopped_fixture_prints_no_winner():
    rows = _rows(
        {"raw_lr": [0.8] * 3, "hog_lr": [0.85] * 3, "knn1_raw": [0.5] * 3, "cnn": [0.4] * 3},
        status_override=(("cnn", 1), "budget_stopped"),
    )
    text = vc.render_report(_result(rows))
    assert "no verdict: cnn budget_stopped on seed 1" in text
    assert "winner:" not in text and "CNN does not beat" not in text


def test_errored_arm_prints_no_verdict():
    rows = _rows(
        {"raw_lr": [0.8] * 3, "hog_lr": [0.85] * 3, "knn1_raw": [0.5] * 3, "cnn": [0.9] * 3},
        status_override=(("hog_lr", 0), "errored"),
    )
    assert "no verdict: hog_lr errored on seed 0" in vc.render_report(_result(rows))


def test_losing_case_is_rendered():
    rows = _rows(
        {
            "raw_lr": [0.70, 0.71, 0.72],
            "hog_lr": [0.90, 0.91, 0.90],
            "knn1_raw": [0.5, 0.5, 0.5],
            "cnn": [0.60, 0.61, 0.62],
        }
    )
    text = vc.render_report(_result(rows))
    assert "winner: HOG + LR" in text and "CNN does not beat HOG + LR" in text


def test_winning_case_is_rendered():
    rows = _rows(
        {
            "raw_lr": [0.70, 0.71, 0.72],
            "hog_lr": [0.80, 0.81, 0.80],
            "knn1_raw": [0.5, 0.5, 0.5],
            "cnn": [0.95, 0.96, 0.95],
        }
    )
    text = vc.render_report(_result(rows))
    assert "winner: CNN" in text and "CNN beats every other arm" in text


def test_gap_inside_tolerance_is_no_clear_winner():
    rows = _rows(
        {
            "raw_lr": [0.70, 0.71, 0.72],
            "hog_lr": [0.80, 0.90, 0.70],
            "knn1_raw": [0.5, 0.5, 0.5],
            "cnn": [0.82, 0.88, 0.72],
        }
    )
    text = vc.render_report(_result(rows))
    assert "no clear winner" in text and "winner:" not in text.replace("no clear winner", "")


def test_report_states_latency_definition_and_threads():
    rows = _rows(
        {"raw_lr": [0.7] * 3, "hog_lr": [0.8] * 3, "knn1_raw": [0.5] * 3, "cnn": [0.9] * 3}
    )
    text = vc.render_report(_result(rows))
    assert "n=200" in text and "raw uint8 image to a label" in text and "threads=1" in text
    assert "majority-class floor" in text
