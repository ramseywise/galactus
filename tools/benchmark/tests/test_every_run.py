"""Every run directory has a wrapper or a gap entry, and what a wrapper must do.

The wrapper here reads a made-up run in a temp directory. No run's eval is started and
nothing is written outside `tmp_path`.
"""

from __future__ import annotations

import dataclasses
import json
import math
import os
from datetime import UTC, datetime
from pathlib import Path

import pytest

from tools.benchmark import reasons
from tools.benchmark.record import _RUN_NAME, DEFAULT_OUT_DIR, validate_record
from tools.benchmark.runs_adapters import (
    GAPS_FILE,
    RUNS_ROOT,
    WRAPPERS,
    RunRefusedError,
    Wrapper,
    coverage_problems,
    load_gaps,
    main,
    permille,
    read_summary,
    run_directories,
    write_run,
)

FIXTURES = Path(__file__).parent / "fixtures"
UNREADABLE = reasons.RUN_OUTPUT_UNREADABLE
MTIME = datetime(2026, 12, 10, 10, 0, tzinfo=UTC)
NINE_RUNS = {
    "ai/deep-research",
    "ai/document-assistant",
    "ai/knowledge-graph",
    "ai/marketing-comms",
    "ai/marketing-comms-ts",
    "ai/order-voice",
    "ml/best-time-to-call-challenge",
    "ml/columnar-transforms",
    "ml/credit",
    "ml/customer segmentation",
    "ml/experiment-readout",
    "ml/fraud",
    "ml/lending",
    "ml/text-encoder",
}
MADE_UP = Wrapper(
    run="ai/made up",
    summary_glob="reports/*.summary.json",
    source_field="source",
    denominator_field="scored",
    headline="line_f1_permille",
    fields={"line_f1_permille": "rates.line_f1", "scored": "scored", "llm_calls": "llm_calls"},
    fixture="not-a-tracked-file.json",
)


def summary(**over) -> dict:
    base = {"source": "live", "scored": 12, "llm_calls": 30, "rates": {"line_f1": 66.7}}
    return {k: v for k, v in (base | over).items() if v is not None}


@pytest.fixture(autouse=True)
def default_records_and_gaps_untouched():
    def listing() -> dict[str, int] | None:
        if not DEFAULT_OUT_DIR.exists():
            return None
        return {p.name: p.stat().st_mtime_ns for p in DEFAULT_OUT_DIR.iterdir()}

    before, gaps = listing(), GAPS_FILE.read_bytes()
    yield
    assert listing() == before
    assert GAPS_FILE.read_bytes() == gaps


class World:
    def __init__(self, tmp_path: Path) -> None:
        self.runs = tmp_path / "runs"
        self.out = tmp_path / "records"
        self.reports = self.runs / MADE_UP.run / "reports"
        self.reports.mkdir(parents=True)
        (self.runs / "ml").mkdir()

    def put(self, content: object, name: str = "one") -> None:
        text = content if isinstance(content, str) else json.dumps(content)
        path = self.reports / f"{name}.summary.json"
        path.write_text(text, encoding="utf-8")
        os.utime(path, (MTIME.timestamp(), MTIME.timestamp()))

    def main(self, run: str = MADE_UP.run) -> int:
        return main([run], wrappers=[MADE_UP], runs_root=self.runs, out_dir=self.out)


@pytest.fixture
def world(tmp_path) -> World:
    return World(tmp_path)


# ---- the two lists cover the real directories ------------------------------------------------


# Runs are local until `.gitignore` lists them by name, and these two are not listed, so a
# checkout from git (CI) does not hold them. Their absence is expected; where they exist
# they are checked like every other run. Drop a name from here when its run is committed.
# `ml/customer segmentation` left git in 1daca69 (real customer records, local-only).
NOT_COMMITTED = {
    "ai/marketing-comms-ts",  # until H2 (plan 2026-12-26-ts-reference-project.md) lists it in .gitignore
    "ai/order-voice",
    "ml/best-time-to-call-challenge",
    "ml/customer segmentation",
}


def test_every_real_run_has_exactly_one_of_wrapper_or_gap() -> None:
    expected_absent = {f"{run}: listed, but no such directory" for run in NOT_COMMITTED}
    problems = coverage_problems(RUNS_ROOT, WRAPPERS, load_gaps())
    assert [p for p in problems if p not in expected_absent] == []
    assert {w.run for w in WRAPPERS} | set(load_gaps()) == NINE_RUNS


def test_every_real_run_name_is_one_a_record_accepts() -> None:
    assert [run for run in run_directories(RUNS_ROOT) if not _RUN_NAME.fullmatch(run)] == []


def test_missing_group_directory_names_its_runs(world) -> None:
    (world.runs / "ml").rmdir()
    assert coverage_problems(world.runs, [MADE_UP], {"ml/credit": "why"}) == [
        "ml/credit: listed, but no such directory"
    ]


def fixture_problem(wrapper: Wrapper, fixtures: Path = FIXTURES) -> str | None:
    """Why this wrapper cannot read its own tracked live summary, or None."""
    try:
        read_summary(wrapper, json.loads((fixtures / wrapper.fixture).read_text(encoding="utf-8")))
    except (OSError, ValueError, RunRefusedError) as exc:
        return f"{wrapper.run}: {exc}"
    return None


def test_every_registered_wrapper_reads_its_fixture() -> None:
    assert [p for w in WRAPPERS if (p := fixture_problem(w))] == []


def test_a_wrapper_that_can_only_refuse_fails_the_fixture_check(tmp_path) -> None:
    wrapper = dataclasses.replace(MADE_UP, fixture="f.json")
    assert fixture_problem(wrapper, tmp_path)  # no fixture at all
    (tmp_path / "f.json").write_text(json.dumps(summary(source=None)), encoding="utf-8")
    assert "scripted" in str(fixture_problem(wrapper, tmp_path))
    (tmp_path / "f.json").write_text(json.dumps(summary()), encoding="utf-8")
    assert fixture_problem(wrapper, tmp_path) is None


def test_coverage_names_each_kind_of_problem(world) -> None:
    run = MADE_UP.run
    assert coverage_problems(world.runs, [MADE_UP], {}) == []
    assert coverage_problems(world.runs, [], {run: "why"}) == []
    assert coverage_problems(world.runs, [], {}) == [f"{run}: no wrapper and no gaps.json entry"]
    assert coverage_problems(world.runs, [MADE_UP], {run: "why"}) == [
        f"{run}: in both the wrappers and gaps.json"
    ]
    gone = dataclasses.replace(MADE_UP, run="ai/gone")
    assert coverage_problems(world.runs, [MADE_UP, gone], {"ml/gone": "why"}) == [
        "ai/gone: listed, but no such directory",
        "ml/gone: listed, but no such directory",
    ]


def test_loose_files_and_hidden_names_are_not_runs(world) -> None:
    (world.runs / "ml" / "LTV.ipynb").write_text("{}", encoding="utf-8")
    for name in ("_shared", ".cache", "__pycache__"):
        (world.runs / "ml" / name).mkdir()
    assert coverage_problems(world.runs, [MADE_UP], {}) == []
    (world.runs / "ml" / "new run").mkdir()
    assert coverage_problems(world.runs, [MADE_UP], {}) == [
        "ml/new run: no wrapper and no gaps.json entry"
    ]


@pytest.mark.parametrize("content", ["[]", '{"ai/x": ""}', '{"ai/x": null}', "{"])
def test_gaps_file_without_reasons_is_refused(tmp_path, content: str) -> None:
    path = tmp_path / "gaps.json"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(ValueError):
        load_gaps(path)


# ---- what a wrapper writes -------------------------------------------------------------------


def test_wrapper_writes_a_valid_record(world) -> None:
    world.put(summary())
    assert world.main() == 0
    (path,) = world.out.iterdir()
    record = json.loads(path.read_text(encoding="utf-8"))
    validate_record(record)
    assert record["kind"] == "run_eval" and record["source"] == "live"
    assert record["metrics"] == {"line_f1_permille": 667, "scored": 12, "llm_calls": 30}
    assert record["not_applicable"] == {}
    assert record["source_file"] == "runs/ai/made up/reports/one.summary.json"
    assert record["source_mtime"] == MTIME.isoformat()
    assert path.stem == record["build_id"] == "run-eval-ai-made-up-20261210T100000Z"


def test_second_run_over_the_same_summary_refuses_to_overwrite(world, capsys) -> None:
    world.put(summary())
    assert world.main() == 0
    (path,) = world.out.iterdir()
    before = path.read_bytes()
    assert world.main() == 2
    assert "already exists" in capsys.readouterr().err
    assert path.read_bytes() == before


def test_missing_non_headline_number_is_a_named_reason(world) -> None:
    world.put(summary(llm_calls=None))
    assert world.main() == 0
    (path,) = world.out.iterdir()
    record = json.loads(path.read_text(encoding="utf-8"))
    assert record["not_applicable"] == {"llm_calls": UNREADABLE}


@pytest.mark.parametrize(
    ("content", "reason"),
    [
        (summary(rates={}), UNREADABLE),
        (summary(rates={"line_f1": 66.71}), UNREADABLE),
        (summary(rates=[66.7]), UNREADABLE),
        (summary(scored=0, rates={"line_f1": 0.0}), UNREADABLE),
        (summary(scored=None), UNREADABLE),
        (summary(scored=True), UNREADABLE),
        (summary(source="maybe"), UNREADABLE),
        (summary(source=None), "scripted"),
        (summary(source="scripted"), "scripted"),
        ([], UNREADABLE),
        ("{", UNREADABLE),
    ],
)
def test_unusable_summary_exits_2_and_writes_nothing(world, capsys, content, reason) -> None:
    world.put(content)
    assert world.main() == 2
    err = capsys.readouterr().err
    assert MADE_UP.run in err and reason in err
    assert not world.out.exists()


def test_no_summary_or_two_summaries_refuse(world) -> None:
    with pytest.raises(RunRefusedError, match=f"{UNREADABLE}: 0 files"):
        write_run(MADE_UP, runs_root=world.runs, out_dir=world.out)
    world.put(summary(), "one")
    world.put(summary(), "two")
    with pytest.raises(RunRefusedError, match=f"{UNREADABLE}: 2 files"):
        write_run(MADE_UP, runs_root=world.runs, out_dir=world.out)
    assert not world.out.exists()


def test_run_without_a_wrapper_exits_2_with_its_gap_reason(world, capsys) -> None:
    assert world.main("ml/credit") == 2
    err = capsys.readouterr().err
    assert "ml/credit" in err and load_gaps()["ml/credit"] in err
    assert world.main("ml/unheard-of") == 2
    assert "no gaps.json entry" in capsys.readouterr().err
    assert not world.out.exists()


def test_permille_rounding() -> None:
    for printed, stored in ((66.7, 667), (0, 0), (0.1, 1), (100, 1000), (100.0, 1000), (29.3, 293)):
        assert permille(printed) == stored
    assert all(permille(n / 10) == n for n in range(1001))
    for bad in (66.71, 0.4983, -1, 100.1, 1e300, True, None, "66.7", [66.7], math.nan, math.inf):
        assert permille(bad) is None
