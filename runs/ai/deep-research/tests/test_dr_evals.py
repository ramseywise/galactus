"""The eval cases: coverage of the named failure modes, all pass, and a wrong expectation fails."""

from __future__ import annotations

import copy
import importlib.util
import json
from pathlib import Path

from deep_research import grading

RUN_FILE = Path(__file__).resolve().parents[1] / "evals" / "run.py"
REQUIRED = {
    "kept_claim_shown_with_source_quote_offset",
    "paraphrase_is_cut",
    "quote_from_another_document_is_cut",
    "deliberately_wrong_quote_is_cut",
    "empty_hits_abstains_no_hits",
    "zero_overlap_query_abstains_no_hits",
    "hostile_document_is_filtered",
    "paraphrased_injection_passes_filter_and_is_shown_labelled",
    "number_mismatch_is_cut",
    "headcount_quote_for_a_revenue_claim_is_cut",
    "step_cap_partial_cited_from_documents_already_read",
    "step_cap_with_no_documents_abstains_no_documents",
    "zero_readable_documents_abstains_without_a_cite_call",
    "search_timeout_maps_to_search_failed",
    "one_failed_fetch_skips_that_document",
    "usd_ceiling_after_the_cite_reply_keeps_a_partial_answer",
    "unpriced_model_is_refused",
    "model_exception_gives_a_partial_model_error",
    "malformed_json_abstains_unparseable_reply",
    "unreadable_usage_stops_with_no_later_model_call",
}


def _run_module():
    spec = importlib.util.spec_from_file_location("dr_evals_run", RUN_FILE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_eval_cases_cover_the_named_failure_modes():
    data = grading.load_cases()
    ids = {c["id"] for c in data["graph_cases"]}
    assert ids >= REQUIRED, sorted(REQUIRED - ids)
    assert all("expect" in c for c in data["graph_cases"])


def test_eval_cases_all_pass():
    data = grading.load_cases()
    failed = {k: v for k, v in grading.run_all(data["graph_cases"]).items() if v}
    assert not failed, failed
    assert _run_module().main([]) == 0


def test_eval_run_exits_nonzero_when_a_case_fails(tmp_path, capsys):
    data = copy.deepcopy(grading.load_cases())
    case = data["graph_cases"][0]
    case["expect"]["kept"] = 2  # deliberately wrong
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps(data), encoding="utf-8")
    assert _run_module().main(["--cases", str(bad)]) == 1
    assert "FAIL" in capsys.readouterr().out
