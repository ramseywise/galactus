"""The readout end to end, on synthetic data with known effects."""

from __future__ import annotations

import json

import pytest
import readout_data as rd


@pytest.fixture(scope="module")
def readout(readout_run):
    return readout_run.build_readout(seed=0, n_boot=60)


def _by_name(readout):
    return {s["name"]: s for s in readout["sections"]}


def test_every_gate_as_designed(readout_run, readout):
    g = readout_run.gates(readout)
    assert all(g.values()), g


def test_exactly_two_abstentions(readout):
    abstained = sorted(s["name"] for s in readout["sections"] if s["kind"] == "abstain")
    assert abstained == ["did_violated", "ipw (non-overlap)"]


def test_hidden_confounder_is_biased_unabstained_and_labelled(readout_run, readout):
    s = _by_name(readout)["ipw (hidden confounder)"]
    assert abs(s["effect"] - rd.TRUE_CONFOUNDED) > 0.10
    assert s["kind"] == "effect"
    md = readout_run.render_md(readout)
    assert "no unmeasured confounding: not checked by any diagnostic here" in md
    assert "estimate shown, assumption unverifiable" in md


def test_underpowered_prints_inconclusive_never_no_effect(readout_run, readout):
    md = readout_run.render_md(readout)
    assert "INCONCLUSIVE" in md
    assert "no effect detected" not in md.split("randomised_underpowered")[1].split("##")[0]
    assert "balanced" not in md.lower() and "clean" not in md.lower()


def test_stopped_early_is_labelled_and_mann_whitney_exploratory(readout_run, readout):
    md = readout_run.render_md(readout)
    assert "biased away from zero" in md
    assert "exploratory, uncorrected for peeking" in md


def test_srm_failure_abstains(readout_run):
    ds = rd.randomised(n=20_000, seed=3, treated_share=0.55, name="srm_bad")
    s = readout_run.readout_experiment(ds)
    assert s["kind"] == "abstain" and s["reason"] == "sample ratio mismatch"


def test_post_treatment_covariate_refused_in_run(readout_run):
    from ml.causal.guards import PostTreatmentCovariateError

    ds = rd.randomised(n=2_000, seed=4)
    ds.timing = {"x_pre": "post"}
    with pytest.raises(PostTreatmentCovariateError):
        readout_run.readout_experiment(ds)


def test_cli_writes_readout_and_sweep(readout_run, tmp_path):
    assert readout_run.main(["--out", str(tmp_path), "--seed-sweep", "2"]) == 0
    payload = json.loads((tmp_path / "readout.json").read_text())
    assert payload["seed_sweep"]["n_seeds"] == 2
    assert set(payload["seed_sweep"]["pass_rate"]) == set(payload["gates"])
    assert "Appendix: seed sweep" in (tmp_path / "readout.md").read_text()


def test_did_gate_fails_when_the_interval_excludes_the_truth(readout_run):
    section = {"name": "did", "kind": "effect", "effect": 1.0, "truth": 2.0, "ci": (0.5, 1.5)}
    assert readout_run.gates({"sections": [section]}) == {"did": False}
    covering = {**section, "ci": (1.5, 2.5)}
    assert readout_run.gates({"sections": [covering]}) == {"did": True}
