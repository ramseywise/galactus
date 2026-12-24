"""Gold PRD fixtures: provisional labels, loaded and checked against the rule."""

import json
import shutil

import pytest

from prototyper.evalkit.gold import GOLD_DIR, load_gold
from prototyper.evalkit.run import rule_route
from prototyper.sections import repo_root

CASES = load_gold()


def test_gold_set_loads_with_every_class():
    assert len(CASES) == 7
    assert {c.track for c in CASES} >= {"agent", "ml", "unknown"}
    assert any(c.ml_component for c in CASES)  # hybrid
    assert any(c.seeded_missing for c in CASES)  # seeded-incomplete
    assert any(c.size_band == "very_small" and c.track == "unknown" for c in CASES)  # thin


def test_every_label_is_provisional():
    assert all(c.source == "provisional" for c in CASES)
    assert "PROVISIONAL" in json.loads((GOLD_DIR / "labels.json").read_text())["_note"]


@pytest.mark.parametrize("case", CASES, ids=lambda c: c.id)
def test_prd_passes_intake(case, started):
    state, _ctx = started(case.text)
    assert state["prd_sha256"]


@pytest.mark.parametrize("case", CASES, ids=lambda c: c.id)
def test_rule_never_routes_to_the_other_track(case):
    got = rule_route(case.text, repo_root())
    print(f"{case.id}: label={case.track} rule={got}")
    if case.track == "unknown":
        assert got is None
    else:
        assert got in (None, case.track)
    if case.rule_should_route:
        assert got == case.track, f"{case.id} is labelled rule_should_route but abstained"


def test_named_routing_cases():
    by_id = {c.id: c for c in CASES}
    assert rule_route(by_id["ml-churn"].text, repo_root()) == "ml"
    assert by_id["ml-churn"].rule_should_route
    assert rule_route(by_id["ml-product-language"].text, repo_root()) is None
    assert rule_route(by_id["thin-one-line"].text, repo_root()) is None


def test_word_counts_in_range():
    for c in CASES:
        words = len(c.text.split())
        if c.id != "thin-one-line":
            assert 150 <= words <= 400, (c.id, words)


def _copy(tmp_path):
    dst = tmp_path / "gold"
    shutil.copytree(GOLD_DIR, dst)
    return dst


def test_unlabelled_file_is_rejected(tmp_path):
    dst = _copy(tmp_path)
    (dst / "extra.md").write_text("x")
    with pytest.raises(ValueError, match="without a label"):
        load_gold(dst)


def test_missing_file_bad_band_and_empty_text_are_rejected(tmp_path):
    dst = _copy(tmp_path)
    (dst / "injected.md").unlink()
    with pytest.raises(ValueError, match="missing"):
        load_gold(dst)
    dst = _copy(tmp_path / "b")
    (dst / "injected.md").write_text("  \n")
    with pytest.raises(ValueError, match="empty"):
        load_gold(dst)
    dst = _copy(tmp_path / "c")
    labels = json.loads((dst / "labels.json").read_text())
    labels["cases"][0]["size_band"] = "huge"
    (dst / "labels.json").write_text(json.dumps(labels))
    with pytest.raises(ValueError, match="size_band"):
        load_gold(dst)
    labels["cases"][0]["size_band"] = "small"
    labels["cases"][0]["id"] = "Bad_Id"
    (dst / "labels.json").write_text(json.dumps(labels))
    with pytest.raises(ValueError, match="kebab"):
        load_gold(dst)
