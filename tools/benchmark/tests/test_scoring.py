"""Scorer tests. Keys, salts and findings are synthetic, built in memory or in a temp directory."""

from __future__ import annotations

import itertools
import json
import re
import shutil
import tempfile
from pathlib import Path

import pytest

from review.models import (
    REPORTER_ID_PREFIX,
    MergeDecision,
    Reporter,
    ReporterDispatchEntry,
    ReviewFinding,
)
from tools.benchmark import reasons
from tools.benchmark.harness import HIDDEN_ENV, salted_id
from tools.benchmark.scoring import (
    DEFAULT_REVIEW_REPEATS,
    MAX_FINDING_SPAN,
    SeedEntry,
    SeedKey,
    aggregate,
    load_key,
    score,
    verdict_for,
)

SALT = b"0123456789abcdef"
FILE_A = "unit_a.py"
FILE_B = "unit_b.py"


def entry(name="s1", file=FILE_A, start=10, end=12, dimension="safety"):
    return SeedEntry(name, file, start, end, dimension)


def key_of(*seeds: SeedEntry) -> SeedKey:
    return SeedKey(tuple(seeds), SALT)


def finding(n=1, reporter="safety", files=((FILE_A, 11, 11),), impact="important") -> ReviewFinding:
    prefix = REPORTER_ID_PREFIX[Reporter(reporter)]
    locs = []
    for path, start, end in files:
        loc: dict = {"path": path}
        if start is not None:
            loc["start_line"] = start
        if end is not None:
            loc["end_line"] = end
        locs.append(loc)
    return ReviewFinding.model_validate(
        {
            "id": f"{prefix}-{n:03d}",
            "reporter": reporter,
            "category": "security",
            "evidence_state": "verified",
            "location": {"files": locs, "symbols": []},
            "claim": {"title": "t", "observation": "o"},
            "severity": {"source_native": "warning", "merge_impact": impact},
            "basis": [],
            "comment_type": "suggestion",
            "quoted_span": "x",
        }
    )


def dispatch(*statuses: tuple[str, str]) -> list[ReporterDispatchEntry]:
    return [
        ReporterDispatchEntry(
            reporter=Reporter(r),
            status=s,
            skip_reason="synthetic" if s == "skipped" else None,
        )
        for r, s in statuses
    ]


ALL_DONE = dispatch(("safety", "completed"), ("correctness", "completed"))


# ---- matching ------------------------------------------------------------------------------


def test_overlapping_same_dimension_catches():
    r = score([finding()], key_of(entry()), ALL_DONE)
    assert (r["caught"], r["n"], r["missed_ids"], r["unmatched"]) == (1, 1, [], {})


def test_touching_edge_overlaps():
    assert score([finding(files=((FILE_A, 12, 20),))], key_of(entry()), ALL_DONE)["caught"] == 1


def test_non_overlapping_scores_zero_and_is_unmatched():
    r = score([finding(files=((FILE_A, 20, 21),))], key_of(entry()), ALL_DONE)
    assert r["caught"] == 0 and r["unmatched"] == {"safety": 1}


def test_wrong_dimension_scores_zero():
    r = score([finding(reporter="correctness")], key_of(entry()), ALL_DONE)
    assert r["caught"] == 0 and r["unmatched"] == {"correctness": 1}


def test_wrong_file_scores_zero():
    assert score([finding(files=((FILE_B, 11, 11),))], key_of(entry()), ALL_DONE)["caught"] == 0


def test_over_wide_finding_catches_nothing_and_is_unmatched():
    wide = finding(files=((FILE_A, 1, MAX_FINDING_SPAN + 1),))
    r = score([wide], key_of(entry()), ALL_DONE)
    assert r["caught"] == 0 and r["unmatched"] == {"safety": 1}


def test_inverted_span_catches_nothing_and_is_unmatched():
    # The model refuses end < start at validation; assignment skips that, so the scorer's own
    # guard is what keeps an inverted span (12..10 would overlap seed 10..12) from scoring.
    bad = finding(files=((FILE_A, 12, 12),))
    bad.location.files[0].end_line = 10
    r = score([bad], key_of(entry()), ALL_DONE)
    assert r["caught"] == 0 and r["unmatched"] == {"safety": 1}


def test_span_at_the_limit_still_matches():
    ok = finding(files=((FILE_A, 1, MAX_FINDING_SPAN),))
    assert score([ok], key_of(entry()), ALL_DONE)["caught"] == 1


def test_multi_file_finding_matched_per_file_entry():
    f = finding(files=((FILE_B, 1, 2), (FILE_A, 11, 11)))
    assert score([f], key_of(entry()), ALL_DONE)["caught"] == 1


def test_no_start_line_is_unmatched():
    f = finding(files=((FILE_A, None, None),))
    r = score([f], key_of(entry()), ALL_DONE)
    assert r["caught"] == 0 and r["unmatched"] == {"safety": 1}


def test_missing_end_line_means_end_equals_start():
    assert score([finding(files=((FILE_A, 11, None),))], key_of(entry()), ALL_DONE)["caught"] == 1
    assert score([finding(files=((FILE_A, 13, None),))], key_of(entry()), ALL_DONE)["caught"] == 0


def test_one_finding_catches_one_seed_only():
    k = key_of(entry("s1", start=10, end=12), entry("s2", start=11, end=13))
    r = score([finding()], k, ALL_DONE)
    assert r["caught"] == 1 and len(r["missed_ids"]) == 1


def test_one_seed_caught_once_second_finding_unmatched():
    r = score([finding(1), finding(2)], key_of(entry()), ALL_DONE)
    assert r["caught"] == 1 and r["unmatched"] == {"safety": 1}


def test_by_dimension_counts():
    k = key_of(entry("s1"), entry("s2", FILE_B, 5, 6, "correctness"))
    r = score([finding()], k, ALL_DONE)
    assert r["by_dimension"] == {
        "correctness": {"caught": 0, "n": 1},
        "safety": {"caught": 1, "n": 1},
    }


# ---- order independence (FC-010) -----------------------------------------------------------


def outcome(findings, key):
    r = score(list(findings), key, ALL_DONE)
    return (r["caught"], json.dumps(r["unmatched"], sort_keys=True), tuple(r["missed_ids"]))


def test_two_findings_one_seed_every_permutation_same():
    fs = [finding(1, files=((FILE_A, 10, 10),)), finding(2, files=((FILE_A, 12, 12),))]
    k = key_of(entry())
    results = {outcome(p, k) for p in itertools.permutations(fs)}
    assert len(results) == 1


def test_two_seeds_one_finding_every_permutation_same():
    fs = [finding(1, files=((FILE_A, 11, 11),)), finding(2, files=((FILE_B, 1, 1),))]
    k = key_of(entry("s1", start=10, end=12), entry("s2", start=11, end=13))
    results = {outcome(p, k) for p in itertools.permutations(fs)}
    assert len(results) == 1


def test_three_findings_two_seeds_every_permutation_same():
    fs = [
        finding(1, files=((FILE_A, 11, 11),)),
        finding(2, files=((FILE_A, 11, 12), (FILE_B, 5, 5))),
        finding(3, files=((FILE_B, 5, 6),)),
    ]
    k = key_of(entry("s1"), entry("s2", FILE_B, 5, 6))
    results = {outcome(p, k) for p in itertools.permutations(fs)}
    assert len(results) == 1


# ---- empty inputs and incomplete reviews ---------------------------------------------------


def test_zero_seed_key_is_seeds_empty():
    assert score([finding()], key_of(), ALL_DONE) == {"reason": reasons.SEEDS_EMPTY}


def test_no_findings_all_completed_is_real_zero():
    r = score([], key_of(entry()), ALL_DONE)
    assert (r["caught"], r["n"]) == (0, 1) and r["unmatched"] == {}


@pytest.mark.parametrize(
    "d",
    [
        dispatch(("safety", "completed"), ("correctness", "failed")),
        dispatch(("safety", "completed"), ("correctness", "dropped")),
        dispatch(("safety", "completed"), ("correctness", "skipped")),
        dispatch(("safety", "failed")),
        [],
    ],
    ids=["failed", "dropped", "skipped", "none-completed", "empty"],
)
def test_incomplete_review_gives_reason_and_no_counts(d):
    r = score([], key_of(entry()), d)
    assert r == {"reason": reasons.REVIEW_INCOMPLETE}


def test_aggregate_refuses_empty_and_reason_only():
    with pytest.raises(ValueError):
        aggregate([])
    with pytest.raises(ValueError):
        aggregate([{"reason": reasons.REVIEW_INCOMPLETE}])
    good = score([finding()], key_of(entry()), ALL_DONE)
    with pytest.raises(ValueError):
        aggregate([good, {"reason": reasons.REVIEW_INCOMPLETE}])


def test_aggregate_caught_2_3_3():
    runs = [{"caught": c, "n": 3, "unmatched": {"safety": u}} for c, u in ((2, 1), (3, 0), (3, 4))]
    assert aggregate(runs) == {
        "runs": 3,
        "caught_min": 2,
        "caught_max": 3,
        "caught_median": 3,
        "unmatched_min": 0,
        "unmatched_max": 4,
    }


def test_aggregate_one_run_is_runs_one():
    r = aggregate([{"caught": 1, "n": 2, "unmatched": {}}])
    assert r["runs"] == 1 and r["caught_min"] == r["caught_max"] == 1


def test_default_repeats_constant():
    assert DEFAULT_REVIEW_REPEATS == 3


# ---- verdict_for ---------------------------------------------------------------------------


def test_verdict_for_skipped_failed_and_empty_are_insufficient():
    for d in (
        dispatch(("safety", "completed"), ("correctness", "skipped")),
        dispatch(("safety", "completed"), ("correctness", "failed")),
        [],
        dispatch(("safety", "skipped")),
    ):
        assert verdict_for([], d, []) == MergeDecision.INSUFFICIENT_CONTEXT


def test_verdict_for_all_completed_matches_compute_verdict():
    assert verdict_for([], ALL_DONE, []) == MergeDecision.APPROVE
    blocker = finding(impact="blocker")
    assert verdict_for([blocker], ALL_DONE, []) == MergeDecision.REQUEST_CHANGES


def test_verdict_for_does_not_mutate_dispatch():
    d = dispatch(("safety", "completed"), ("correctness", "skipped"))
    verdict_for([], d, [])
    assert d[1].status == "skipped"


# ---- reading the key -----------------------------------------------------------------------


def hidden_with_key(tmp_path: Path, salt: bytes = SALT, key: object | None = "default") -> Path:
    d = tmp_path / "hidden"
    d.mkdir()
    (d / "salt").write_bytes(salt)
    if key == "default":
        key = {
            "seeds": [
                {
                    "name": "s1",
                    "file": FILE_A,
                    "start_line": 10,
                    "end_line": 12,
                    "dimension": "safety",
                    "contract": "c",
                }
            ]
        }
    if key is not None:
        (d / "seed_key.json").write_text(json.dumps(key))
    return d


def test_load_key_roundtrip(tmp_path):
    k = load_key(hidden_with_key(tmp_path))
    assert k is not None and k.seeds[0].file == FILE_A and k.salt == SALT


def test_load_key_from_environment(tmp_path, monkeypatch):
    monkeypatch.setenv(HIDDEN_ENV, str(hidden_with_key(tmp_path)))
    assert load_key() is not None


def test_unreadable_key_gives_not_readable(tmp_path):
    k = load_key(hidden_with_key(tmp_path, key=None))
    assert score([], k, ALL_DONE) == {"reason": reasons.HIDDEN_TESTS_NOT_READABLE}


def test_malformed_key_gives_not_readable(tmp_path):
    assert load_key(hidden_with_key(tmp_path, key={"seeds": [{"name": "x"}]})) is None


def test_short_salt_gives_not_readable(tmp_path):
    k = load_key(hidden_with_key(tmp_path, salt=b"x" * 15))
    assert score([finding()], k, ALL_DONE) == {"reason": reasons.HIDDEN_TESTS_NOT_READABLE}


def test_unset_environment_gives_not_readable(monkeypatch):
    monkeypatch.delenv(HIDDEN_ENV, raising=False)
    assert load_key() is None


def test_missed_seed_is_recomputed_salted_id_and_output_holds_no_location(tmp_path):
    k = load_key(hidden_with_key(tmp_path))
    r = score([], k, ALL_DONE)
    assert r["missed_ids"] == [salted_id("seed", "s1", SALT)]
    assert re.fullmatch(r"seed:[0-9a-f]{6}", r["missed_ids"][0])
    text = json.dumps(r)
    assert FILE_A not in text and "10" not in text and "12" not in text


def test_repr_of_key_hides_everything():
    text = repr(key_of(entry()))
    assert FILE_A not in text and "10" not in text and "0123456789abcdef" not in text


def test_load_key_refuses_a_hidden_dir_inside_the_checkout(tmp_path):
    from tools.benchmark.harness import _CHECKOUT

    inside = Path(tempfile.mkdtemp(prefix="hidden-in-checkout-", dir=_CHECKOUT))
    try:
        built = hidden_with_key(tmp_path)
        for item in built.iterdir():
            if item.is_dir():
                shutil.copytree(item, inside / item.name)
            else:
                shutil.copy(item, inside / item.name)
        assert load_key(built) is not None
        assert load_key(inside) is None
    finally:
        shutil.rmtree(inside, ignore_errors=True)
