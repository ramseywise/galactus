"""Sidecar tests for the D1 harness: write/load, validation, refusals, arm and run mixing."""

from __future__ import annotations

import json
import sys
from dataclasses import asdict, replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import eval_sidecar as es
from eval_cases import Case, load_outputs

START = datetime(2026, 1, 1, 0, 0, 0, tzinfo=UTC)
END = datetime(2026, 1, 1, 0, 0, 5, tzinfo=UTC)
RESP = SimpleNamespace(transcript="plain", retries=1, input_tokens=10, output_tokens=5)


def case(case_id: str = "c1") -> Case:
    return Case(case_id, "rag", "prompt", "minimum", "small")


def normal(case_id: str = "c1", arm: str = "grounded", run_id: str = "r1", text: str = "out"):
    return es.build_sidecar(case_id, arm, run_id, RESP, (START, END), [], text, [], cost_usd=0.5)


def put(directory: Path, sidecar: es.Sidecar, text: str = "out") -> None:
    (directory / f"{sidecar.case_id}.md").write_text(text)
    es.write_sidecar(directory, sidecar)


def test_degraded_marker_is_the_banner_not_the_word() -> None:
    assert es.has_degraded_marker("DEGRADED") is False
    assert es.has_degraded_marker("**DEGRADED RETRIEVAL** — x") is True


def test_build_sidecar_sets_degraded_from_the_transcript() -> None:
    resp = SimpleNamespace(
        transcript="**DEGRADED RETRIEVAL** — stale", retries=0, input_tokens=1, output_tokens=1
    )
    sc = es.build_sidecar("c1", "grounded", "r1", resp, (START, END), [], "out", [])
    assert sc.degraded is True
    assert sc.retrieval_ran is True
    assert sc.output_sha256 == es.sha256_text("out")


def test_normal_sidecar_round_trips(tmp_path: Path) -> None:
    sc = es.build_sidecar(
        "c1", "grounded", "r1", RESP, (START, END), [{"ts": "x"}], "out",
        [es.QueryLine("q", "course", 2)], cost_usd=1.25,
    )  # fmt: skip
    path = es.write_sidecar(tmp_path, sc)
    assert es.load_sidecar(path) == sc


def test_refused_sidecar_round_trips_and_never_reads_a_response(tmp_path: Path) -> None:
    sc = es.build_refused_sidecar("c1", "baseline", "r1", (START, END), "out", "cost failed")
    assert sc.stopped == "refused" and sc.input_tokens == 0 and sc.log_rows == []
    assert es.load_sidecar(es.write_sidecar(tmp_path, sc)) == sc


def _mutated(tmp_path: Path, sc: es.Sidecar, **changes: object) -> Path:
    data = asdict(sc) | changes
    path = tmp_path / "bad.sidecar.json"
    path.write_text(json.dumps(data))
    return path


REFUSED = es.build_refused_sidecar("c1", "baseline", "r1", (START, END), "out", "why")


@pytest.mark.parametrize(
    "changes",
    [
        {"reason": ""},
        {"reason": None},
        {"input_tokens": 3},
        {"cost_usd": 0.1},
        {"retries": 1},
        {"log_rows": [{"a": 1}]},
        {"query_lines": [{"query": "q", "domain": "course", "hits": 1}]},
        {"degraded": True},
        {"retrieval_ran": True},
        {"output_sha256": "abc"},
        {"stopped": "other"},
    ],
)
def test_refused_sidecar_must_carry_the_fixed_placeholders(tmp_path: Path, changes: dict) -> None:
    with pytest.raises(es.SidecarError):
        es.load_sidecar(_mutated(tmp_path, REFUSED, **changes))


def test_refused_sidecar_missing_reason_key_raises(tmp_path: Path) -> None:
    data = asdict(REFUSED)
    del data["reason"]
    path = tmp_path / "x.sidecar.json"
    path.write_text(json.dumps(data))
    with pytest.raises(es.SidecarError):
        es.load_sidecar(path)


def test_normal_sidecar_with_a_reason_raises(tmp_path: Path) -> None:
    with pytest.raises(es.SidecarError):
        es.load_sidecar(_mutated(tmp_path, normal(), reason="why"))


@pytest.mark.parametrize(
    "changes",
    [
        {"arm": "other"},
        {"schema": 2},
        {"retries": "1"},
        {"input_tokens": True},
        {"cost_usd": -1},
        {"output_sha256": "z" * 64},
        {"window_start": "2026-01-01T00:00:00"},
        {"window_start": "2026-01-02T00:00:00+00:00"},
        {"retrieval_ran": False},
        {"window_end": "not a date"},
    ],
)
def test_invalid_normal_sidecars_raise(tmp_path: Path, changes: dict) -> None:
    with pytest.raises(es.SidecarError):
        es.load_sidecar(_mutated(tmp_path, normal(), **changes))


def test_baseline_arm_claiming_retrieval_raises(tmp_path: Path) -> None:
    with pytest.raises(es.SidecarError):
        es.load_sidecar(_mutated(tmp_path, normal(arm="baseline"), retrieval_ran=True))


def test_missing_key_and_bad_json_raise(tmp_path: Path) -> None:
    data = asdict(normal())
    del data["run_id"]
    path = tmp_path / "m.sidecar.json"
    path.write_text(json.dumps(data))
    with pytest.raises(es.SidecarError, match="run_id"):
        es.load_sidecar(path)
    path.write_text("{not json")
    with pytest.raises(es.SidecarError):
        es.load_sidecar(path)


def test_write_refuses_an_invalid_sidecar(tmp_path: Path) -> None:
    with pytest.raises(es.SidecarError):
        es.write_sidecar(tmp_path, replace(normal(), input_tokens=-1))
    assert list(tmp_path.iterdir()) == []


def test_load_sidecars_returns_each_case(tmp_path: Path) -> None:
    put(tmp_path, normal("c1"))
    put(tmp_path, normal("c2"))
    found = es.load_sidecars([case("c1"), case("c2")], tmp_path)
    assert set(found) == {"c1", "c2"}


def test_load_sidecars_refuses_an_output_with_no_sidecar(tmp_path: Path) -> None:
    (tmp_path / "c1.md").write_text("out")
    with pytest.raises(es.SidecarError, match="c1"):
        es.load_sidecars([case("c1")], tmp_path)


def test_load_sidecars_on_an_empty_dir_with_outputs_present_raises(tmp_path: Path) -> None:
    (tmp_path / "c1.md").write_text("out")
    (tmp_path / "c2.md").write_text("out")
    with pytest.raises(es.SidecarError) as err:
        es.load_sidecars([case("c1"), case("c2")], tmp_path)
    assert "c1" in str(err.value) and "c2" in str(err.value)


def test_load_sidecars_refuses_an_edited_output(tmp_path: Path) -> None:
    put(tmp_path, normal("c1"))
    (tmp_path / "c1.md").write_text("edited")
    with pytest.raises(es.SidecarError, match="sha256"):
        es.load_sidecars([case("c1")], tmp_path)


def test_load_sidecars_refuses_a_sidecar_filed_under_another_case(tmp_path: Path) -> None:
    (tmp_path / "c1.md").write_text("out")
    es.write_sidecar(tmp_path, normal("c2"))
    (tmp_path / "c2.sidecar.json").rename(tmp_path / "c1.sidecar.json")
    with pytest.raises(es.SidecarError, match="c2"):
        es.load_sidecars([case("c1")], tmp_path)


def test_load_sidecars_never_scores_a_refused_case(tmp_path: Path) -> None:
    (tmp_path / "c1.md").write_text("out")
    es.write_sidecar(
        tmp_path, es.build_refused_sidecar("c1", "baseline", "r1", (START, END), "out", "x")
    )
    with pytest.raises(es.SidecarError, match="refused"):
        es.load_sidecars([case("c1")], tmp_path)


def test_two_arms_raise_naming_both_groups(tmp_path: Path) -> None:
    put(tmp_path, normal("c1", arm="grounded"))
    put(tmp_path, normal("c2", arm="baseline"))
    found = es.load_sidecars([case("c1"), case("c2")], tmp_path)
    with pytest.raises(es.SidecarError) as err:
        es.check_single_arm(found)
    assert "grounded -> c1" in str(err.value) and "baseline -> c2" in str(err.value)


def test_two_run_ids_raise(tmp_path: Path) -> None:
    put(tmp_path, normal("c1", run_id="r1"))
    put(tmp_path, normal("c2", run_id="r2"))
    found = es.load_sidecars([case("c1"), case("c2")], tmp_path)
    with pytest.raises(es.SidecarError, match="run_id"):
        es.check_single_run(found)
    assert es.check_single_arm(found) == "grounded"


def test_load_outputs_knows_the_run_files(tmp_path: Path) -> None:
    for name in ("c1.md", "c1.sidecar.json", "c1.transcript.txt", "ledger.jsonl"):
        (tmp_path / name).write_text("x")
    assert load_outputs([case("c1")], tmp_path)[2] == []
    (tmp_path / "stray.txt").write_text("x")
    assert load_outputs([case("c1")], tmp_path)[2] == ["stray.txt"]


def test_a_misnamed_file_is_still_unexpected(tmp_path: Path) -> None:
    (tmp_path / "c1.md").write_text("x")
    (tmp_path / "c-1.md").write_text("x")
    assert load_outputs([case("c1")], tmp_path)[2] == ["c-1.md"]
