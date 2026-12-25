"""Slice A1, steps 4 and 8: the retrieval comparison script and its decision rule.

The script runs as a subprocess on the seed-0 corpus and store from the shared fixtures, with
`_offline` replacing the default client factory. `decide` is imported by path and tested as a
pure function.
"""

from __future__ import annotations

import importlib.util
import json
import math
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

pytest_plugins = ["da_shared_fixtures"]
pytestmark = pytest.mark.usefixtures("_offline")

DA_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = DA_ROOT / "evals" / "retrieval.py"
RECORD = DA_ROOT / "evals" / "retrieval_decision.json"
ARMS = ("current", "lexical", "dense", "rrf", "blend")
GROUPS = ("easy", "synonym", "cross_language", "no_name", "two_topics", "hard")
FIGURES = ("recall@1", "recall@5", "mrr", "ndcg@10")

# The rule as the plan fixed it, in the words the module docstring must carry.
RULE_PHRASES = (
    "Three outcomes, on the 95%\ninterval of the paired nDCG@10 difference (rrf minus blend) on the pooled hard set:",
    "(i) rrf if the interval's low end is strictly above 0",
    "(ii) blend (measured) if its high end is\nstrictly below 0",
    "(iii) otherwise blend (default, not measured)",
    "fewer than 10% of rows",
    '"arms did not separate"',
    '"no interval"',
)


def _load_script() -> Any:
    spec = importlib.util.spec_from_file_location("a1_retrieval_script", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def script() -> Any:
    return _load_script()


@pytest.fixture(scope="module")
def run_output(corpus_seed0, ingested_seed0, tmp_path_factory) -> dict[str, Any]:
    record = tmp_path_factory.mktemp("record") / "decision.json"
    result = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--corpus",
            str(corpus_seed0),
            "--db",
            str(ingested_seed0.db),
            "--seed",
            "0",
            "--record",
            str(record),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    payload = next(
        json.loads(line.removeprefix("RESULTS_JSON "))
        for line in result.stdout.splitlines()
        if line.startswith("RESULTS_JSON ")
    )
    return {"stdout": result.stdout, "payload": payload, "record": json.loads(record.read_text())}


def test_banner_caveats_and_decision_line_are_printed(run_output):
    out = run_output["stdout"]
    assert out.splitlines()[0] == "DATA: SYNTHETIC"
    assert "weak dense signal:" in out
    assert "carry only the counterparty name as lexical signal" in out
    assert 'so "beats current" is indicative only' in out
    assert any(line.startswith("decision: ") for line in out.splitlines())
    assert "tie order, not signal" in out
    assert "latency: this machine, one run, no warm-up control" in out


def test_counts_are_printed(run_output):
    payload = run_output["payload"]
    assert payload["no_clause_excluded"] == 20
    assert isinstance(payload["empty_current"], int)
    assert "no_clause rows excluded" in run_output["stdout"]
    assert "empty list from current" in run_output["stdout"]
    assert set(payload["differ_share"]) >= {"hard", "synonym", "cross_language"}


def test_every_arm_and_group_has_four_finite_numbers_in_unit_range(run_output):
    results = run_output["payload"]["results"]
    assert set(results) == set(GROUPS)
    for group in GROUPS:
        assert set(results[group]) == set(ARMS)
        for arm in ARMS:
            for name in FIGURES:
                value = results[group][arm][name]
                assert math.isfinite(value) and 0.0 <= value <= 1.0, (group, arm, name)


def test_latency_has_median_and_p95_per_arm(run_output):
    latency = run_output["payload"]["latency"]
    assert set(latency) == set(ARMS)
    for arm in ARMS:
        median, p95 = latency[arm]["median_ms"], latency[arm]["p95_ms"]
        assert math.isfinite(median) and math.isfinite(p95)
        assert p95 >= median >= 0.0, arm
    assert "p99" not in run_output["stdout"]


def test_record_agrees_with_the_printed_decision_line(run_output):
    line = next(x for x in run_output["stdout"].splitlines() if x.startswith("decision: "))
    record = run_output["record"]
    assert set(record) == {"outcome", "decision_line", "seed"}
    assert record["decision_line"] == line
    assert record["outcome"] == run_output["payload"]["decision"]["outcome"]
    assert record["outcome"] in {"i", "ii", "iii"}
    expected_label = {"i": "rrf", "ii": "blend (measured)", "iii": "blend (default, not measured)"}
    assert line.startswith(f"decision: {expected_label[record['outcome']]} (")


def test_seed0_run_equals_the_staged_record(run_output):
    staged = json.loads(RECORD.read_text("utf-8"))
    assert run_output["record"]["outcome"] == staged["outcome"]
    assert run_output["record"]["decision_line"] == staged["decision_line"]
    assert staged["seed"] == 0


def test_script_writes_no_file_without_the_flag(corpus_seed0, ingested_seed0, tmp_path):
    before = set(DA_ROOT.rglob("*.json"))
    result = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--corpus",
            str(corpus_seed0),
            "--db",
            str(ingested_seed0.db),
        ],
        capture_output=True,
        text=True,
        check=False,
        cwd=tmp_path,
    )
    assert result.returncode == 0, result.stderr
    assert set(DA_ROOT.rglob("*.json")) == before
    assert list(tmp_path.iterdir()) == []


# --- outcome -> selected arm ------------------------------------------------------------------


@pytest.mark.parametrize(("code", "arm"), [("i", "rrf"), ("ii", "blend"), ("iii", "blend")])
def test_each_outcome_selects_its_arm(script, code, arm):
    assert script.selected_arm(code) == arm


def test_an_outcome_the_rule_does_not_define_selects_nothing(script):
    with pytest.raises(KeyError):
        script.selected_arm("iv")


@pytest.mark.parametrize(
    ("diffs", "arm"),
    [([0.2, 0.3, 0.25, 0.4, 0.3], "rrf"), ([-0.2, -0.3, -0.25, -0.4, -0.3], "blend")],
)
def test_decide_feeds_the_selected_arm(script, diffs, arm):
    assert script.selected_arm(script.decide(diffs).code) == arm


def test_printed_selected_arm_line_follows_the_outcome_and_the_table(run_output, script):
    payload = run_output["payload"]
    arm = script.selected_arm(payload["decision"]["outcome"])
    chosen = payload["results"]["hard"][arm]["ndcg@10"]
    base = payload["results"]["hard"]["current"]["ndcg@10"]
    verdict = "beats" if chosen > base else "does not beat"
    line = next(x for x in run_output["stdout"].splitlines() if x.startswith("selected arm"))
    assert line.startswith(
        f"selected arm ({arm}) {verdict} current on hard-set nDCG@10: {chosen:.3f} vs {base:.3f}"
    )


# --- decide(): the rule as a pure function ----------------------------------------------------


def test_decide_all_zero_diffs_is_default_and_did_not_separate(script):
    outcome = script.decide([0.0] * 20)
    assert outcome.code == "iii"
    assert outcome.label == "blend (default, not measured)"
    assert outcome.reason == "arms did not separate"


def test_decide_all_positive_diffs_selects_rrf(script):
    outcome = script.decide([0.2, 0.3, 0.25, 0.4, 0.3])
    assert (outcome.code, outcome.label) == ("i", "rrf")


def test_decide_all_negative_diffs_selects_blend_measured(script):
    outcome = script.decide([-0.2, -0.3, -0.25, -0.4, -0.3])
    assert (outcome.code, outcome.label) == ("ii", "blend (measured)")


def test_decide_mixed_diffs_spanning_zero_is_default_without_a_winner(script):
    outcome = script.decide([0.5, -0.5, 0.4, -0.4, 0.3, -0.3])
    assert outcome.code == "iii"
    assert outcome.reason == "arms differed without a clear winner"


def test_decide_single_diff_has_no_interval(script):
    outcome = script.decide([0.3])
    assert outcome.code == "iii"
    assert outcome.reason == "no interval"
    assert script.decide([]).reason == "no interval"


def test_module_docstring_carries_the_rule_text(script):
    doc = " ".join((script.__doc__ or "").split())
    for phrase in RULE_PHRASES:
        assert " ".join(phrase.split()) in doc, phrase
    assert "never described as evidence" in doc
