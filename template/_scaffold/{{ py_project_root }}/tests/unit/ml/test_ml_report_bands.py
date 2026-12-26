"""The two report sections: counts beside rates, thin slices count-only, caveats from the result."""

from __future__ import annotations

import re

import numpy as np
import pandas as pd
import pytest
from sklearn.datasets import load_breast_cancer

from ml.evaluation.band import choose_band
from ml.evaluation.errors import error_slice_table, score_deciles
from ml.reporting.html import render_report
from ml.workflows.classification import run_classification


def _folds(n, k=5):
    idx = np.arange(n)
    return [(np.setdiff1d(idx, idx[i::k]), idx[i::k]) for i in range(k)]


@pytest.fixture(scope="module")
def base():
    frame = load_breast_cancer(as_frame=True).frame.rename(columns={"target": "malignant"})
    return run_classification(frame, target="malignant", models=["logistic"], calibrate=False)


def _slices(levels, y, flagged):
    n = len(y)
    return error_slice_table(
        y,
        flagged,
        pd.DataFrame({"seg": levels}),
        ["seg"],
        deciles=score_deciles(np.linspace(0, 1, n)),
        cost_fp=1.0,
        cost_fn=4.0,
    )


def _with(base, **fields):
    import copy

    result = copy.copy(base)
    model = copy.copy(base.models[0])
    for k, v in fields.items():
        setattr(model, k, v)
    result.models = [model]
    return result


def _band(**kw):
    rng = np.random.default_rng(0)
    p = rng.random(2000)
    y = (rng.random(2000) < p).astype(int)
    args = {"cost_fp": 1.0, "cost_fn": 4.0, "review_cost": 0.5}
    args.update(kw)
    return choose_band(y, p, _folds(2000), **args)


def _table(n_bad=150):
    rng = np.random.default_rng(1)
    levels = np.array(["a"] * 400 + ["b"] * 400 + ["thin"] * 40 + ["<script>"] * n_bad)
    y = (rng.random(len(levels)) < 0.4).astype(int)
    return _slices(levels, y, rng.random(len(levels)) < 0.5)


def test_both_sections_render_with_counts_the_thin_section_and_the_stipulated_label(base):
    html = render_report(_with(base, error_slices=_table(), decision_band=_band()))
    assert "Errors by slice" in html and "Automate, review or reject" in html
    assert "Too few rows to rank" in html
    assert "<td>400</td>" in html
    assert "stipulated" in html.lower()
    assert re.search(r"slices were compared", html) and "partly chance" in html


def test_results_without_them_render_neither(base):
    html = render_report(base)
    assert "Errors by slice" not in html and "Automate, review or reject" not in html
    assert "Requested, not produced" not in html


def test_levels_are_escaped(base):
    html = render_report(_with(base, error_slices=_table()))
    assert "<script>" not in html and "&lt;script&gt;" in html


def test_empty_review_band_is_stated(base):
    html = render_report(_with(base, decision_band=_band(review_cost=2.0)))
    assert "No review band at this cost" in html


def test_both_measurement_sentences_and_stipulated_in_the_comparison_block(base):
    html = render_report(_with(base, decision_band=_band()))
    assert "all rows" in html and "held-out folds" in html
    block = html[html.index("Held-out cost of the band") :]
    block = block[: block.index("</p>")]
    assert "stipulated" in block


def test_low_count_rows_print_no_rate(base):
    html = render_report(_with(base, error_slices=_table()))
    section = html[html.index("Too few rows to rank") :]
    section = section[: section.index("</ul>")]
    assert "thin" in section and "40 rows" in section
    assert "rate" not in section.split("</p>", 1)[1]


def test_zero_rankable_slices_says_so_and_prints_no_table(base):
    rng = np.random.default_rng(2)
    levels = np.array(["a"] * 30 + ["b"] * 30)
    table = _slices(levels, rng.integers(0, 2, 60), rng.random(60) < 0.5)
    html = render_report(_with(base, error_slices=table))
    section = html[html.index("Errors by slice") :]
    assert "No slice has enough rows to rank" in section
    assert "False-negative rate" not in section


def test_tied_scores_say_tied_not_no_band(base):
    y = np.array([0, 1] * 500)
    band = choose_band(
        y, np.full(1000, 0.3), _folds(1000), cost_fp=1.0, cost_fn=4.0, review_cost=0.5
    )
    html = render_report(_with(base, decision_band=band))
    assert "scores are tied" in html and "No review band at this cost" not in html


def test_no_saving_is_printed_when_the_band_is_dearer(base):
    import dataclasses

    band = dataclasses.replace(_band(), total_cost=10.0, single_threshold_cost=5.0)
    html = render_report(_with(base, decision_band=band))
    assert "higher than the single threshold" in html and "Saving" not in html


def test_not_produced_is_printed(base):
    import copy

    result = copy.copy(base)
    result.not_produced = [{"what": "decision band for logistic", "reason": "cost_fp not given"}]
    html = render_report(result)
    assert "Requested, not produced" in html and "cost_fp not given" in html
