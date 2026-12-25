"""Lending passes its slice columns and a stipulated review cost through the real path (M2)."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

_SRC = Path(__file__).resolve().parents[1] / "src"


def _toolkit_available() -> bool:
    try:
        import experiments.record  # noqa: F401
        import ml.workflows.classification  # noqa: F401
    except Exception:  # noqa: BLE001
        return False
    return True


requires_toolkit = pytest.mark.skipif(not _toolkit_available(), reason="toolkit not importable")


def _load_run_module():
    if "lending_run" in sys.modules:
        return sys.modules["lending_run"]
    spec = importlib.util.spec_from_file_location("lending_run", _SRC / "run.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules["lending_run"] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def dry(tmp_path_factory):
    import synthetic
    from frame import SEED, prepare_frame

    run_mod = _load_run_module()
    out = tmp_path_factory.mktemp("bands")
    df = prepare_frame(synthetic.clean_frame(SEED))
    summary, result = run_mod.run_pipeline(
        df, n_splits=5, models=["logistic"], report_path=out / "report.html", summary_json=None
    )
    return summary, result, out / "report.html"


def _walk(node):
    yield node
    if isinstance(node, dict):
        for v in node.values():
            yield from _walk(v)
    elif isinstance(node, list):
        for v in node:
            yield from _walk(v)


@requires_toolkit
def test_the_run_calls_the_band_and_slice_code(dry):
    """Not the substring in the coverage row: the real path produced both blocks."""
    summary, result, _ = dry
    entry = summary["models"][0]
    assert entry["decision_band"]["bands"], "no band came out of the run"
    assert "error_slices" in entry
    assert result.models[0].decision_band is not None
    assert result.models[0].error_slices is not None


@requires_toolkit
def test_band_rows_sum_to_the_row_count_and_the_review_cost_is_labelled(dry):
    summary, _, _ = dry
    entry = summary["models"][0]
    assert sum(b["n"] for b in entry["decision_band"]["bands"]) == summary["n_rows"]
    assert entry["threshold"]["STIPULATED_COSTS"]["cost_review"] == 0.5
    assert entry["decision_band"]["STIPULATED_COSTS"]["cost_review"] == 0.5


@requires_toolkit
def test_the_sliced_columns_are_named_and_absent_ones_are_listed(dry):
    from frame import SLICE_COLUMNS

    summary, result, _ = dry
    block = summary["models"][0]["error_slices"]
    # The synthetic twin has none of the six columns: all are skipped as absent, and
    # only the score deciles are sliced.
    assert set(block["skipped"]) == set(SLICE_COLUMNS)
    assert set(block["skipped"].values()) == {"absent"}
    sliced = {r.column for r in result.models[0].error_slices.rows}
    assert sliced == {"score_decile"}


@requires_toolkit
def test_report_shows_both_sections_and_the_label(dry):
    html = dry[2].read_text(encoding="utf-8")
    assert "Errors by slice" in html and "Review" in html and "stipulated" in html.lower()


@requires_toolkit
def test_summary_is_aggregate_only_and_json_native(dry):
    summary, _, _ = dry
    for node in _walk(summary):
        if isinstance(node, dict):
            assert not {"rows", "row_index", "y_prob", "index"} & set(node)
    entry = summary["models"][0]
    for key in ("decision_band", "error_slices"):
        for node in _walk(entry[key]):
            if isinstance(node, list):
                assert len(node) <= 20
    # No default= : every value must already be JSON-native (ints are ints, not numpy).
    assert json.loads(json.dumps(summary)) == summary


@requires_toolkit
def test_a_missing_slice_column_does_not_abort(dry):
    from frame import SLICE_COLUMNS

    assert "term" in SLICE_COLUMNS  # the synthetic frame lacks it and the run still finished
    assert dry[0]["models"], "the run produced no models"


def test_stipulated_constants_are_labelled_in_the_source():
    src = (_SRC / "frame.py").read_text(encoding="utf-8")
    assert "COST_REVIEW = 0.5" in src and "STIPULATED" in src
