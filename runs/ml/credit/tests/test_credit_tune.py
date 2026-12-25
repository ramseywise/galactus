"""`--tune` end to end on synthetic rows: a tuned row beside the untuned one, the
baseline untouched, the budget recorded, and nothing tuned unless asked."""

from __future__ import annotations

import json

import pytest

pytest.importorskip("sklearn")

TRIALS = 2
INNER = 3  # the toolkit's default inner fold count


def _summary(credit_run, argv):
    written = credit_run.main(["--dry-run", *argv])
    return json.loads((written.parent / "summary.json").read_text())


def test_tune_adds_a_tuned_row_and_keeps_the_baseline(credit_run):
    summary = _summary(credit_run, ["--tune", "--tune-trials", str(TRIALS)])
    by_name = {m["name"]: m for m in summary["models"]}
    assert set(by_name) == {"logistic", "logistic_tuned"}

    tuned = by_name["logistic_tuned"]
    assert tuned["tuned"] is True
    assert tuned["is_baseline"] is False
    assert by_name["logistic"]["is_baseline"] is True
    assert "tuned" not in by_name["logistic"]
    assert summary["verdict"]["baseline"] == "logistic"

    k = summary["split"]["n_splits"]
    block = tuned["tuning"]
    assert isinstance(block["n_fits"], int)
    assert block["n_fits"] == (k + 1) * (TRIALS * INNER + 1)
    assert block["n_trials"] == TRIALS
    assert len(block["fold_best_params"]) == k
    assert summary["tuning"]["n_fits"] == block["n_fits"]
    assert summary["skipped"] == {}


def test_default_run_has_no_tuning(credit_run):
    summary = _summary(credit_run, [])
    assert "tuning" not in summary
    assert not any(m["name"].endswith("_tuned") for m in summary["models"])
    assert all("tuned" not in m for m in summary["models"])


@pytest.mark.parametrize("bad", ["0", "-3", "many"])
def test_bad_trial_count_is_a_parser_error(credit_run, bad):
    with pytest.raises(SystemExit) as exc:
        credit_run.main(["--dry-run", "--tune", "--tune-trials", bad])
    assert exc.value.code == 2
