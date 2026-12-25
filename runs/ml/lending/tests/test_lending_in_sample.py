"""Pins which side of the in-sample contradiction is right (plan M2, step 1).

The toolkit selects the threshold out of fold (`in_sample=False`); lending's summary used
to hard-code `SELECTED_IN_SAMPLE: True`. The summary now reads the field.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace as Ns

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
def pipeline(tmp_path_factory):
    import synthetic
    from frame import SEED, prepare_frame

    run_mod = _load_run_module()
    out = tmp_path_factory.mktemp("insample")
    df = prepare_frame(synthetic.clean_frame(SEED))
    summary, result = run_mod.run_pipeline(
        df,
        n_splits=5,
        models=["logistic"],
        report_path=out / "report.html",
        summary_json=None,
    )
    return summary, result


@requires_toolkit
def test_toolkit_path_selects_out_of_fold(pipeline):
    _, result = pipeline
    threshold = result.models[0].threshold
    assert threshold.in_sample is False
    assert len(threshold.fold_thresholds) == 5


@requires_toolkit
def test_summary_reports_out_of_fold_and_drops_the_hard_coded_key(pipeline):
    summary, _ = pipeline
    block = next(m for m in summary["models"] if m["name"] == "logistic")["threshold"]
    assert block["in_sample"] is False
    assert block["n_folds"] == 5
    assert block["deployable_threshold_selected_on"] == "all rows"
    assert "SELECTED_IN_SAMPLE" not in block
    assert "SELECTED_IN_SAMPLE" not in json.dumps(summary)


def test_summary_reads_the_field_not_a_constant(tmp_path):
    from summary import summarise

    def model(in_sample):
        return Ns(
            name="m",
            is_baseline=True,
            metrics=Ns(average_precision=0.6, roc_auc=0.7, prevalence=0.4, brier_score=0.2),
            fit_seconds=1.0,
            calibration=None,
            threshold=Ns(
                threshold=0.3,
                precision=0.5,
                recall=0.5,
                n_flagged=10,
                expected_cost=1.0,
                cost_at_default=2.0,
                savings_vs_default=1.0,
                in_sample=in_sample,
                fold_thresholds=(0.3, 0.2),
            ),
        )

    for flag in (True, False):
        m = model(flag)
        result = Ns(
            n_rows=100,
            n_features=5,
            sampling="class_weight",
            class_balance={"0": 60, "1": 40},
            split_plan=Ns(kind="stratified_group", n_splits=5),
            skipped=[],
            beats_baseline=lambda: None,
            models=[m],
            baseline=m,
            best=m,
        )
        block = summarise(result, out=tmp_path / "r.html")["models"][0]["threshold"]
        assert block["in_sample"] is flag
        assert block["n_folds"] == 2
