"""The run script end to end, on synthetic rows."""

from __future__ import annotations

import json

import pytest

import credit_frame as cf
from credit_synthetic import N_UNIQUE

pytest.importorskip("sklearn")


@pytest.fixture
def tracked_outputs(credit_run):
    """The paths only a real UCI run may touch, with their state before the test."""
    from runs._shared.parity import INDEX_ROOT

    def state():
        summary = credit_run.SUMMARY_PATH
        return (
            summary.read_bytes() if summary.exists() else None,
            sorted(p.name for p in INDEX_ROOT.iterdir()),
        )

    return state


def test_dry_run_writes_only_to_temp(credit_run, tracked_outputs):
    before = tracked_outputs()
    written = credit_run.main(["--dry-run"])
    assert tracked_outputs() == before

    summary = json.loads((written.parent / "summary.json").read_text())
    assert summary["frame"] == {"name": "synthetic"}
    assert summary["n_rows"] == N_UNIQUE
    model = summary["models"][0]
    assert all(model[k] is not None for k in ("pr_auc", "roc_auc", "brier"))
    assert "threshold" not in model

    record = json.loads(written.read_text())
    assert record["metrics"]["logistic_brier"] == pytest.approx(model["brier"])


def test_summary_holds_no_per_row_field(credit_run):
    written = credit_run.main(["--dry-run"])
    summary = json.loads((written.parent / "summary.json").read_text())

    def longest(node) -> int:
        if isinstance(node, dict):
            return max([0, *map(longest, node.values())])
        if isinstance(node, list):
            return max([len(node), *map(longest, node)])
        return 0

    assert longest(summary) < 10


def test_standin_routes_to_its_loader_and_writes_nothing(
    credit_run, tracked_outputs, monkeypatch, raw
):
    monkeypatch.setattr(credit_run, "load_standin", lambda: cf.prepare_frame(raw))
    monkeypatch.setattr(credit_run, "load_frame", lambda: pytest.fail("read the UCI frame"))
    before = tracked_outputs()
    assert credit_run.main(["--frame", "standin", "--models", "logistic"]) is None
    assert tracked_outputs() == before


def test_dry_run_rejects_the_standin(credit_run):
    with pytest.raises(SystemExit):
        credit_run.main(["--dry-run", "--frame", "standin"])


def test_real_run_is_blocked_without_the_file(credit_run, monkeypatch, tmp_path):
    missing = tmp_path / "absent.csv"
    monkeypatch.setattr(credit_run, "load_frame", lambda: cf.load_frame(missing))
    with pytest.raises(FileNotFoundError, match=r"archive\.ics\.uci\.edu"):
        credit_run.main([])
