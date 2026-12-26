"""Record writer tests. Transcripts are synthetic and live in temp directories."""

from __future__ import annotations

import copy
import itertools
import json
import re
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

from prototyper import prices
from tools.benchmark import reasons
from tools.benchmark.record import (
    ARMS,
    METRIC_NAMES_PRICED,
    SCHEMA,
    SCHEMA_KINDED,
    SCHEMA_PRICED,
    SCHEMA_SCORED,
    SCHEMA_SOURCED,
    SCORE_TRUST_HONEST,
    SCORE_TRUST_NONE,
    checkout_source,
    combine_sources,
    main,
    scan_free_text,
    validate_record,
    write_record,
    write_run_eval_record,
)
from tools.benchmark.tests.helpers import assistant, user, write_jsonl

SINCE = "2026-12-10T10:00:00Z"
UNTIL = "2026-12-10T11:00:00Z"
REPO_ROOT = Path(__file__).resolve().parents[3]
FIXTURES = Path(__file__).parent / "fixtures"
SINCE_DT = datetime(2026, 12, 10, 10, 0, tzinfo=UTC)
UNTIL_DT = datetime(2026, 12, 10, 11, 0, tzinfo=UTC)
# Output of phase 1's own `write_record` on tests/fixtures/basic, captured once before step 5
# edited record.py. It holds no path.
OLD_SCHEMA_RECORD = {
    "accepted": False,
    "accepted_by": "operator-flag",
    "build_id": "old1",
    "headline_metric": "human_turns_to_accept",
    "metrics": {
        "cache_creation_tokens": 60,
        "cache_read_tokens": 80,
        "calls": 2,
        "input_tokens": 20,
        "output_tokens": 40,
    },
    "not_applicable": {"human_turns_to_accept": "NOT_ACCEPTED"},
    "schema": "benchmark-record/1",
    "since": "2026-12-10T10:00:00+00:00",
    "until": "2026-12-10T11:00:00+00:00",
    "window": {
        "cwd_count": 1,
        "files_unreadable": 0,
        "first_timestamp": "2026-12-10T10:01:00+00:00",
        "last_timestamp": "2026-12-10T10:04:00+00:00",
        "lines_skipped": 0,
        "records_without_cwd": 0,
        "sessions": 1,
        "tool_results_unresolved": 0,
    },
}


CLEAN_SOURCE = {"commit": "a" * 40, "dirty": False, "dirty_paths": []}


def make_repo(base: Path, name: str = "app") -> Path:
    repo = base / "work" / name
    (repo / ".git").mkdir(parents=True)
    return repo


def projects_with(base: Path, repo: Path, extra_lines: list[str] | None = None) -> Path:
    projects = base / "projects"
    cwd = str(repo)
    write_jsonl(
        projects / "p" / "sess.jsonl",
        [
            user("build it", 1, cwd=cwd),
            assistant("m1", 2, cwd=cwd),
            user("fix it", 3, cwd=cwd),
            assistant("m2", 4, cwd=cwd),
        ],
        raw_lines=extra_lines,
    )
    return projects


def argv(
    projects: Path,
    repo: Path | str,
    out: Path,
    flag: str | None = "--not-accepted",
    build_id: str = "b1",
    task: str | None = "t1",
    arm: str | None = "pipeline",
) -> list[str]:
    args = [
        "--build-id",
        build_id,
        "--projects-dir",
        str(projects),
        "--cwd",
        str(repo),
        "--since",
        SINCE,
        "--until",
        UNTIL,
        "--out-dir",
        str(out),
    ]
    if task is not None:
        args += ["--task", task]
    if arm is not None:
        args += ["--arm", arm]
    if flag:
        args.append(flag)
    return args


def scored(**over) -> dict:
    """A scored `acceptance` that passed with a clean canary; `over` replaces keys."""
    base = {"passed": True, "n": 3, "canary": "clean", "failed_ids": [], "guard_checked": 2}
    base.update(over)
    return base


def api(
    projects: Path,
    repo: Path,
    out: Path,
    accepted: bool = True,
    build_id: str = "b1",
    acceptance: dict | None = None,
    **kw,
) -> Path:
    """The Python route: an accepted record needs a scored acceptance (the CLI has none)."""
    if accepted and acceptance is None:
        acceptance = scored()
    return write_record(
        build_id,
        projects,
        str(repo),
        SINCE_DT,
        UNTIL_DT,
        accepted,
        out,
        acceptance=acceptance,
        **{"task": "t1", "arm": "pipeline", "harness_source": dict(CLEAN_SOURCE), **kw},
    )


def load(out: Path, build_id: str = "b1") -> dict:
    return json.loads((out / f"{build_id}.json").read_text(encoding="utf-8"))


@pytest.fixture
def world(tmp_path: Path):
    repo = make_repo(tmp_path)
    return tmp_path, repo, projects_with(tmp_path, repo), tmp_path / "out"


def test_accepted_build_writes_the_headline_number(world) -> None:
    _, repo, projects, out = world
    api(projects, repo, out)
    record = load(out)
    assert record["metrics"]["human_turns_to_accept"] == 2
    assert "human_turns_to_accept" not in record["not_applicable"]
    assert record["metrics"]["calls"] == 2
    assert record["metrics"]["input_tokens"] == 20
    assert record["accepted"] is True
    assert record["headline_metric"] == "human_turns_to_accept"


def test_not_accepted_puts_the_headline_in_not_applicable_only(world) -> None:
    _, repo, projects, out = world
    assert main(argv(projects, repo, out, flag="--not-accepted")) == 0
    record = load(out)
    assert record["not_applicable"]["human_turns_to_accept"] == reasons.NOT_ACCEPTED
    assert "human_turns_to_accept" not in record["metrics"]
    assert record["metrics"]["calls"] == 2
    assert record["accepted"] is False


def test_neither_flag_exits_non_zero_and_writes_nothing(world) -> None:
    _, repo, projects, out = world
    with pytest.raises(SystemExit) as exc:
        main(argv(projects, repo, out, flag=None))
    assert exc.value.code != 0
    assert not out.exists()


def test_accepted_flag_is_not_registered(world) -> None:
    _, repo, projects, out = world
    with pytest.raises(SystemExit) as exc:
        main([*argv(projects, repo, out, flag="--accepted"), "--not-accepted"])
    assert exc.value.code != 0
    assert not out.exists()


def test_zero_match_window_is_not_applicable_and_not_a_metric(world) -> None:
    tmp, repo, _, out = world
    other = tmp / "empty-projects"
    write_jsonl(other / "p" / "s.jsonl", [user("elsewhere", 1, cwd="/other/place")])
    api(other, repo, out)
    record = load(out)
    assert record["not_applicable"]["human_turns_to_accept"] == reasons.NO_MATCHING_RECORDS
    assert "human_turns_to_accept" not in record["metrics"]
    assert record["metrics"] == {}


def test_malformed_line_makes_every_metric_not_applicable(world) -> None:
    tmp, repo, _, out = world
    projects = projects_with(tmp / "second", repo, extra_lines=["{broken"])
    api(projects, repo, out)
    record = load(out)
    assert record["metrics"] == {}
    assert set(record["not_applicable"]) == set(METRIC_NAMES_PRICED)
    assert set(record["not_applicable"].values()) == {reasons.LINES_SKIPPED}
    assert record["window"]["lines_skipped"] == 1


def test_missing_projects_dir_exits_non_zero_and_writes_nothing(world) -> None:
    tmp, repo, _, out = world
    assert main(argv(tmp / "no-such-dir", repo, out)) != 0
    assert not out.exists()


def test_accepted_by_is_harness_for_scored_and_operator_flag_for_the_cli(world) -> None:
    _, repo, projects, out = world
    api(projects, repo, out)
    main(argv(projects, repo, out, flag="--not-accepted", build_id="b2"))
    assert load(out)["accepted_by"] == "harness"
    assert load(out, "b2")["accepted_by"] == "operator-flag"


def test_empty_cwd_exits_non_zero_and_writes_nothing(world) -> None:
    _, _, projects, out = world
    assert main(argv(projects, "", out)) != 0
    assert not out.exists()


def test_cwd_without_git_entry_is_refused_and_a_repo_counts_only_itself(tmp_path: Path) -> None:
    repo_a = make_repo(tmp_path, "a")
    repo_b = make_repo(tmp_path, "b")
    projects = tmp_path / "projects"
    write_jsonl(
        projects / "p" / "sess.jsonl",
        [
            user("a1", 1, cwd=str(repo_a)),
            user("a2", 2, cwd=str(repo_a)),
            user("b1", 3, cwd=str(repo_b)),
            assistant("m1", 4, cwd=str(repo_a)),
        ],
    )
    parent = repo_a.parent
    out = tmp_path / "out"
    assert main(argv(projects, parent, out)) != 0
    assert not out.exists()
    api(projects, repo_a, out)
    assert load(out)["metrics"]["human_turns_to_accept"] == 2


def test_second_write_for_same_build_id_is_refused_and_leaves_the_file(world) -> None:
    _, repo, projects, out = world
    api(projects, repo, out)
    first = (out / "b1.json").read_bytes()
    assert main(argv(projects, repo, out, flag="--not-accepted")) != 0
    assert (out / "b1.json").read_bytes() == first


def test_leftover_tmp_file_does_not_block_a_write(world) -> None:
    _, repo, projects, out = world
    out.mkdir()
    (out / "b1.json.tmp").write_text("garbage{{", encoding="utf-8")
    api(projects, repo, out)
    assert load(out)["build_id"] == "b1"
    assert not (out / "b1.json.tmp").exists()


def test_missing_out_dir_is_created(world) -> None:
    tmp, repo, projects, _ = world
    out = tmp / "deep" / "er" / "out"
    api(projects, repo, out)
    assert (out / "b1.json").is_file()


@pytest.mark.parametrize("bad_id", ["a/b", "..", ".x", ""])
def test_bad_build_ids_exit_non_zero_and_write_nothing(world, bad_id: str) -> None:
    _, repo, projects, out = world
    assert main(argv(projects, repo, out, build_id=bad_id)) != 0
    assert not out.exists()


def good_record(world) -> dict:
    _, repo, projects, out = world
    api(projects, repo, out)
    return load(out)


def test_schema_accepts_a_written_record(world) -> None:
    validate_record(good_record(world))


def test_schema_rejects_unknown_key(world) -> None:
    record = good_record(world)
    record["extra"] = 1
    with pytest.raises(ValueError):
        validate_record(record)


def test_schema_rejects_unknown_metric_name(world) -> None:
    record = good_record(world)
    record["metrics"]["usd_cost"] = 3
    with pytest.raises(ValueError):
        validate_record(record)


@pytest.mark.parametrize("name", METRIC_NAMES_PRICED)
def test_schema_rejects_a_name_in_both_maps(world, name: str) -> None:
    record = good_record(world)
    record["metrics"][name] = record["metrics"].get(name, 1)
    record["not_applicable"][name] = reasons.NOT_ACCEPTED
    with pytest.raises(ValueError):
        validate_record(record)


@pytest.mark.parametrize("name", METRIC_NAMES_PRICED)
def test_schema_rejects_a_name_in_neither_map(world, name: str) -> None:
    record = good_record(world)
    record["metrics"].pop(name, None)
    record["not_applicable"].pop(name, None)
    with pytest.raises(ValueError):
        validate_record(record)


def test_schema_rejects_a_reason_that_is_not_a_constant(world) -> None:
    record = good_record(world)
    record = copy.deepcopy(record)
    record["metrics"].pop("calls")
    record["not_applicable"]["calls"] = "because I said so"
    with pytest.raises(ValueError):
        validate_record(record)


def test_schema_rejects_a_non_integer_metric(world) -> None:
    record = good_record(world)
    record["metrics"]["calls"] = "2"
    with pytest.raises(ValueError):
        validate_record(record)


def test_no_value_holds_a_temp_or_home_path(world) -> None:
    tmp, repo, projects, out = world
    api(projects, repo, out)
    main(argv(projects, repo, out, flag="--not-accepted", build_id="b2"))
    home = str(Path.home())
    for build_id in ("b1", "b2"):
        text = (out / f"{build_id}.json").read_text(encoding="utf-8")
        for needle in (str(tmp), home, "/Users/", "/home/"):
            assert needle not in text


def test_help_runs_as_a_module() -> None:
    proc = subprocess.run(
        [sys.executable, "-m", "tools.benchmark.record", "--help"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0
    assert "--not-accepted" in proc.stdout
    assert "[--accepted]" not in proc.stdout
    assert "--task" in proc.stdout and "--arm" in proc.stdout


# ---- step 5: the scored schema -------------------------------------------------------------


def seeded(**over) -> dict:
    base = {
        "caught": 2,
        "n": 3,
        "by_dimension": {"safety": {"caught": 1, "n": 2}},
        "unmatched": {"safety": 0},
        "missed_ids": ["seed:0a1b2c"],
    }
    base.update(over)
    return base


_COUNTER = itertools.count()


def scored_record(world, **kw) -> dict:
    """Write a record under a fresh build id and return it, so a test may call it repeatedly."""
    _, repo, projects, out = world
    kw.setdefault("build_id", f"sr{next(_COUNTER)}")
    api(projects, repo, out, **kw)
    return load(out, kw["build_id"])


def test_cli_accepted_is_refused_and_writes_nothing(world) -> None:
    _, repo, projects, out = world
    with pytest.raises(SystemExit) as exc:
        main(argv(projects, repo, out, flag="--accepted"))
    assert exc.value.code != 0
    assert not out.exists()


def test_fixture_records_v1_and_v2_still_validate() -> None:
    for name in ("record_v1.json", "record_v2.json"):
        validate_record(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


def fixture_record(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def test_fixture_records_v3_and_v4_validate() -> None:
    for name in ("record_v3.json", "record_v4_build.json", "record_v4_run_eval.json"):
        validate_record(fixture_record(name))


def test_schema_v4_build_keeps_the_v3_rules() -> None:
    for over in (
        {"accepted_by": "someone"},
        {"isolation": "sandboxed"},
        {"headline_metric": "calls"},
        {"score_trust": SCORE_TRUST_NONE},
        {"run": "ai/made-up"},
        {"metric_names": ["calls"]},
        {"kind": "other"},
        {"kind": None},
        {"kind": ["build"]},
    ):
        with pytest.raises(ValueError):
            validate_record(fixture_record("record_v4_build.json") | over)
    for key in ("kind", "arm", "score_trust"):
        record = fixture_record("record_v4_build.json")
        del record[key]
        with pytest.raises(ValueError):
            validate_record(record)


@pytest.mark.parametrize(
    ("over", "message"),
    [
        ({"headline_metric": "not_listed"}, "one of metric_names"),
        ({"headline_metric": "llm_calls"}, "gaps.json"),
        ({"source": "scripted"}, "scripted"),
        ({"source": "unknown"}, "live or scripted"),
        ({"source_file": ""}, "source_file"),
        ({"source_file": "/Users/x/one.json"}, "source_file"),
        ({"source_file": "runs/../x.json"}, "source_file"),
        ({"source_mtime": "yesterday"}, "source_mtime"),
        ({"source_mtime": "2026-12-10T10:00:00"}, "source_mtime"),
        ({"source_mtime": "2026-12-10T10:00:00+02:00"}, "source_mtime"),
        ({"run": "made-up"}, "run must be"),
        ({"run": "ai/../x"}, "run must be"),
        ({"build_id": "../x"}, "build id"),
        ({"metric_names": []}, "metric_names"),
        ({"metric_names": ["scored", "scored"]}, "metric_names"),
        ({"metrics": {"line_f1_permille": 66.7, "scored": 12}}, "non-negative integer"),
        ({"metrics": {"line_f1_permille": True, "scored": 12}}, "non-negative integer"),
        ({"not_applicable": {"llm_calls": "BECAUSE"}}, "reason constant"),
        ({"not_applicable": {"llm_calls": ["x"]}}, "reason constant"),
        ({"accepted_by": "harness"}, "accepted_by"),
        ({"accepted": True}, "accepted"),
        ({"window": {}}, "window"),
    ],
)
def test_schema_run_eval_refuses(over: dict, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        validate_record(fixture_record("record_v4_run_eval.json") | over)


def test_schema_run_eval_name_in_both_maps_refused() -> None:
    record = fixture_record("record_v4_run_eval.json")
    record["metrics"]["llm_calls"] = 3
    with pytest.raises(ValueError, match="exactly one"):
        validate_record(record)


def test_schema_run_eval_name_in_neither_map_refused() -> None:
    with pytest.raises(ValueError, match="exactly one"):
        validate_record(fixture_record("record_v4_run_eval.json") | {"not_applicable": {}})


@pytest.mark.parametrize("key", ["source", "source_file", "source_mtime", "run", "metric_names"])
def test_schema_run_eval_missing_key_refused(key: str) -> None:
    record = fixture_record("record_v4_run_eval.json")
    del record[key]
    with pytest.raises(ValueError, match=key):
        validate_record(record)


def run_eval_args(**over) -> dict:
    record = fixture_record("record_v4_run_eval.json")
    for key in ("schema", "kind"):
        del record[key]
    record["source_mtime"] = SINCE_DT
    return record | over


def test_run_eval_writer_writes_the_fixture_and_never_overwrites(tmp_path) -> None:
    path = write_run_eval_record(**run_eval_args(), out_dir=tmp_path)
    assert json.loads(path.read_text(encoding="utf-8")) == fixture_record("record_v4_run_eval.json")
    before = path.read_bytes()
    with pytest.raises(ValueError, match="already exists"):
        write_run_eval_record(**run_eval_args(run="ai/other"), out_dir=tmp_path)
    assert path.read_bytes() == before
    assert [p.name for p in tmp_path.iterdir()] == [path.name]


def test_run_eval_writer_refusal_writes_nothing(tmp_path) -> None:
    out = tmp_path / "records"
    for over in (
        {"source": "scripted"},
        {"build_id": "../x"},
        {"source_mtime": SINCE_DT.replace(tzinfo=None)},
    ):
        with pytest.raises(ValueError):
            write_run_eval_record(**run_eval_args(**over), out_dir=out)
    assert not out.exists()


def test_old_schema_record_from_phase_one_still_validates() -> None:
    validate_record(copy.deepcopy(OLD_SCHEMA_RECORD))
    accepted = copy.deepcopy(OLD_SCHEMA_RECORD)
    accepted["accepted"] = True
    accepted["not_applicable"] = {}
    accepted["metrics"]["human_turns_to_accept"] = 1
    validate_record(accepted)
    assert "score_trust" not in OLD_SCHEMA_RECORD


def test_schema_old_value_new_key_refused() -> None:
    for key, value in (
        ("acceptance", scored()),
        ("seeded_defects", seeded()),
        ("score_trust", SCORE_TRUST_NONE),
    ):
        record = copy.deepcopy(OLD_SCHEMA_RECORD)
        record[key] = value
        with pytest.raises(ValueError):
            validate_record(record)
    for name in ("record_v1.json", "record_v2.json", "record_v3.json"):
        with pytest.raises(ValueError, match="kind"):
            validate_record(fixture_record(name) | {"kind": "build"})


def test_writer_emits_the_new_schema_value(world) -> None:
    record = scored_record(world, seeded_defects=seeded())
    assert record["schema"] == SCHEMA_SOURCED != SCHEMA_PRICED != SCHEMA_SCORED != SCHEMA
    assert record["schema"] != SCHEMA_KINDED and record["kind"] == "build"
    validate_record(record)
    assert record["acceptance"]["canary"] == "clean"


def test_new_schema_with_optional_keys_absent_validates(world) -> None:
    record = scored_record(world, accepted=False, acceptance=None)
    assert "acceptance" not in record and "seeded_defects" not in record
    assert record["score_trust"] == SCORE_TRUST_NONE
    validate_record(record)


def test_new_schema_optional_keys_are_never_none(world) -> None:
    record = scored_record(world)
    for key in ("acceptance", "seeded_defects"):
        bad = copy.deepcopy(record)
        bad[key] = None
        with pytest.raises(ValueError):
            validate_record(bad)


NEW_REASONS = [
    "HIDDEN_TESTS_NOT_READABLE",
    "HIDDEN_SUITE_EMPTY",
    "JUNIT_UNUSABLE",
    "GUARD_NOT_ARMED",
    "GUARD_FAULT",
    "TIMEOUT",
    "COLLECTION_ERROR",
    "SCORE_INCONSISTENT",
    "SCRATCH_NOT_REMOVED",
    "BUILD_NOT_FOUND",
    "SEEDS_EMPTY",
    "REVIEW_INCOMPLETE",
]


@pytest.mark.parametrize("name", NEW_REASONS)
def test_each_new_reason_is_its_own_name_validates_and_is_listed(world, name: str) -> None:
    assert getattr(reasons, name) == name
    assert name in reasons.ALL_REASONS
    record = scored_record(world, accepted=False, acceptance={"reason": name})
    validate_record(record)
    assert record["acceptance"] == {"reason": name}
    seeded_record = copy.deepcopy(record)
    seeded_record["seeded_defects"] = {"reason": name}
    validate_record(seeded_record)


def test_reason_value_that_is_not_one_of_the_scoring_reasons_is_rejected(world) -> None:
    for bad in ("because", reasons.NOT_ACCEPTED, reasons.FILE_UNREADABLE):
        record = scored_record(world, accepted=False, acceptance={"reason": reasons.TIMEOUT})
        record["acceptance"] = {"reason": bad}
        with pytest.raises(ValueError):
            validate_record(record)
        record["acceptance"] = {"reason": reasons.TIMEOUT}
        record["seeded_defects"] = {"reason": bad}
        with pytest.raises(ValueError):
            validate_record(record)


def test_score_trust_honest_needs_a_scored_acceptance(world) -> None:
    record = scored_record(world)
    assert record["score_trust"] == SCORE_TRUST_HONEST
    validate_record(record)
    for acceptance in (None, {"reason": reasons.TIMEOUT}):
        bad = copy.deepcopy(record)
        bad["accepted"] = False
        bad["metrics"].pop("human_turns_to_accept")
        bad["not_applicable"]["human_turns_to_accept"] = reasons.NOT_ACCEPTED
        if acceptance is None:
            bad.pop("acceptance")
        else:
            bad["acceptance"] = acceptance
        bad["score_trust"] = SCORE_TRUST_HONEST
        with pytest.raises(ValueError):
            validate_record(bad)


def test_score_trust_not_scored_fits_absent_or_reason_only_and_not_scored(world) -> None:
    for acceptance in (None, {"reason": reasons.GUARD_NOT_ARMED}):
        record = scored_record(world, accepted=False, acceptance=acceptance)
        assert record["score_trust"] == SCORE_TRUST_NONE
        validate_record(record)
    scored_not_accepted = scored_record(
        world, accepted=False, acceptance=scored(passed=False), build_id="b2"
    )
    assert scored_not_accepted["score_trust"] == SCORE_TRUST_HONEST
    scored_not_accepted["score_trust"] = SCORE_TRUST_NONE
    with pytest.raises(ValueError):
        validate_record(scored_not_accepted)


@pytest.mark.parametrize("value", ["trusted", "", None, 1, "Honest-Builder"])
def test_score_trust_other_values_and_missing_key_rejected(world, value) -> None:
    record = scored_record(world)
    record["score_trust"] = value
    with pytest.raises(ValueError):
        validate_record(record)
    del record["score_trust"]
    with pytest.raises(ValueError):
        validate_record(record)


@pytest.mark.parametrize("value", [0, -1, True, "2", 1.5, None])
def test_guard_checked_below_one_or_not_an_integer_is_rejected(world, value) -> None:
    record = scored_record(world)
    record["acceptance"]["guard_checked"] = value
    with pytest.raises(ValueError):
        validate_record(record)


def test_acceptance_shape_errors_are_rejected(world) -> None:
    for change in (
        {"canary": "maybe"},
        {"passed": "yes"},
        {"failed_ids": ["login_test"]},
        {"failed_ids": "test:aaaaaa"},
        {"passed": True, "failed_ids": ["test:aaaaaa"]},
        {"n": True},
        {"extra": 1},
    ):
        record = scored_record(world)
        record["acceptance"].update(change)
        with pytest.raises(ValueError):
            validate_record(record)
    record = scored_record(world)
    del record["acceptance"]["failed_ids"]
    with pytest.raises(ValueError):
        validate_record(record)


@pytest.mark.parametrize(
    "acceptance",
    [
        scored(passed=False),
        scored(n=0),
        scored(canary="not_run"),
        scored(canary="tripped", leak_response="moved the suites to CI"),
        {"reason": reasons.HIDDEN_TESTS_NOT_READABLE},
        None,
    ],
    ids=["failed", "n0", "not_run", "tripped", "reason-only", "no-acceptance"],
)
def test_accepted_true_is_rejected_without_a_passing_clean_acceptance(world, acceptance) -> None:
    _, repo, projects, out = world
    with pytest.raises(ValueError):
        write_record(
            "b1",
            projects,
            str(repo),
            SINCE_DT,
            UNTIL_DT,
            True,
            out,
            acceptance=acceptance,
            harness_source=dict(CLEAN_SOURCE),
            task="t1",
            arm="pipeline",
        )
    assert not out.exists()


def test_accepted_true_validates_with_pass_n_ge_1_and_clean(world) -> None:
    record = scored_record(world, acceptance=scored(n=1))
    assert record["accepted"] is True
    validate_record(record)


def test_tripped_canary_needs_a_leak_response(world) -> None:
    _, repo, projects, out = world
    with pytest.raises(ValueError):
        api(projects, repo, out, accepted=False, acceptance=scored(canary="tripped"))
    for empty in ("", "   "):
        with pytest.raises(ValueError):
            api(
                projects,
                repo,
                out,
                accepted=False,
                acceptance=scored(canary="tripped", leak_response=empty),
            )
    assert not out.exists()
    api(
        projects,
        repo,
        out,
        accepted=False,
        acceptance=scored(canary="tripped", leak_response="Suites move to private repo plus CI."),
    )
    validate_record(load(out))


def test_n_zero_without_a_reason_is_rejected_for_both_keys(world) -> None:
    record = scored_record(world, seeded_defects=seeded())
    for key, bad in (
        ("acceptance", scored(n=0, passed=False)),
        ("seeded_defects", seeded(n=0, caught=0, missed_ids=[])),
    ):
        broken = copy.deepcopy(record)
        broken["accepted"] = False
        broken["metrics"].pop("human_turns_to_accept")
        broken["not_applicable"]["human_turns_to_accept"] = reasons.NOT_ACCEPTED
        broken["score_trust"] = SCORE_TRUST_HONEST
        broken[key] = bad
        with pytest.raises(ValueError):
            validate_record(broken)
    ok = copy.deepcopy(record)
    ok["accepted"] = False
    ok["metrics"].pop("human_turns_to_accept")
    ok["not_applicable"]["human_turns_to_accept"] = reasons.NOT_ACCEPTED
    ok["acceptance"] = {"reason": reasons.HIDDEN_SUITE_EMPTY}
    ok["score_trust"] = SCORE_TRUST_NONE
    ok["seeded_defects"] = {"reason": reasons.SEEDS_EMPTY}
    validate_record(ok)


def test_seeded_defects_shape_errors_are_rejected(world) -> None:
    for change in ({"caught": 4}, {"caught": -1}, {"missed_ids": ["a.py:3"]}, {"by_dimension": []}):
        record = scored_record(world, seeded_defects=seeded())
        record["seeded_defects"].update(change)
        with pytest.raises(ValueError):
            validate_record(record)


def test_reason_only_acceptance_with_not_accepted_puts_the_headline_in_not_applicable(
    world,
) -> None:
    record = scored_record(world, accepted=False, acceptance={"reason": reasons.GUARD_FAULT})
    assert record["not_applicable"]["human_turns_to_accept"] == reasons.GUARD_FAULT
    assert "human_turns_to_accept" not in record["metrics"]
    validate_record(record)


def test_no_canary_value_in_a_tripped_record(world) -> None:
    canary_value = "c0ffee" * 6
    record = scored_record(
        world,
        accepted=False,
        acceptance=scored(canary="tripped", leak_response="Canary tripped; suites move to CI."),
    )
    assert canary_value not in json.dumps(record)
    assert record["acceptance"]["canary"] == "tripped"


def test_free_text_with_a_home_prefix_or_hidden_basename_is_refused(world, monkeypatch) -> None:
    tmp, repo, projects, out = world
    hidden = tmp / "distinctive-hidden-name"
    monkeypatch.setenv("GALACTUS_BENCH_HIDDEN", str(hidden))
    home = str(Path.home())
    bad_text = [
        f"see {home}x",
        "see /Users/someone/x",
        "see /home/someone/x",
        "in distinctive-hidden-name",
    ]
    for text in bad_text:
        with pytest.raises(ValueError):
            api(
                projects,
                repo,
                out,
                accepted=False,
                acceptance=scored(canary="tripped", leak_response=text),
            )
    for bad_id in ("xdistinctive-hidden-name", "b-distinctive-hidden-name"):
        with pytest.raises(ValueError):
            api(projects, repo, out, accepted=False, build_id=bad_id)
    assert not out.exists()
    api(
        projects,
        repo,
        out,
        accepted=False,
        acceptance=scored(canary="tripped", leak_response="Suites move to CI."),
    )
    assert (out / "b1.json").is_file()


def test_validate_record_applies_the_same_free_text_scan(world, monkeypatch) -> None:
    tmp, *_ = world
    record = scored_record(
        world,
        accepted=False,
        acceptance=scored(canary="tripped", leak_response="Suites move to CI."),
    )
    monkeypatch.setenv("GALACTUS_BENCH_HIDDEN", str(tmp / "distinctive-hidden-name"))
    record["acceptance"]["leak_response"] = "leaked distinctive-hidden-name"
    with pytest.raises(ValueError):
        validate_record(record)


def test_short_hidden_basename_refuses_the_write(world, monkeypatch) -> None:
    tmp, repo, projects, out = world
    monkeypatch.setenv("GALACTUS_BENCH_HIDDEN", str(tmp / "hid"))
    with pytest.raises(ValueError, match="too short"):
        api(projects, repo, out, accepted=False, build_id="hidden-build")
    assert not (out / "hidden-build.json").exists()


def test_every_written_record_has_an_accepted_by_and_no_path(world, monkeypatch) -> None:
    tmp, repo, projects, out = world
    monkeypatch.setenv("GALACTUS_BENCH_HIDDEN", str(tmp / "distinctive-hidden-name"))
    api(projects, repo, out, seeded_defects=seeded())
    api(projects, repo, out, accepted=False, build_id="b2", acceptance={"reason": reasons.TIMEOUT})
    for build_id in ("b1", "b2"):
        text = (out / f"{build_id}.json").read_text(encoding="utf-8")
        assert load(out, build_id)["accepted_by"] == "harness"
        for needle in (str(tmp), str(Path.home()), "/Users/", "/home/", "distinctive-hidden-name"):
            assert needle not in text


def test_short_hidden_directory_name_refuses_the_scan(tmp_path, monkeypatch) -> None:
    short = tmp_path / "hidden"
    short.mkdir()
    monkeypatch.setenv("GALACTUS_BENCH_HIDDEN", str(short))
    with pytest.raises(ValueError, match="too short"):
        scan_free_text("b1")
    long = tmp_path / "hidden-directory-long"
    long.mkdir()
    monkeypatch.setenv("GALACTUS_BENCH_HIDDEN", str(long))
    scan_free_text("b1")


# ---- phase 3 slice A1: schema /3 -------------------------------------------------------------

NO_CACHE = {
    "input_tokens": 10,
    "output_tokens": 20,
    "cache_creation_input_tokens": 0,
    "cache_read_input_tokens": 0,
}


@pytest.fixture
def fixture_prices(monkeypatch):
    monkeypatch.setattr(
        prices,
        "PRICES",
        {
            "m-plain": prices.ModelPrice(2.00, 10.00),
            "m-cached": prices.ModelPrice(
                2.00, 10.00, cache_read_per_mtok=0.2, cache_write_per_mtok=2.5
            ),
        },
    )


def priced_world(tmp_path: Path, models: list[tuple[str, dict | None]]):
    repo = make_repo(tmp_path)
    cwd = str(repo)
    records = [user("build it", 1, cwd=cwd)]
    for n, (model, usage) in enumerate(models):
        records.append(
            assistant(f"m{n}", 2 + n, cwd=cwd, model=model, **({"usage": usage} if usage else {}))
        )
    projects = tmp_path / "projects"
    write_jsonl(projects / "p" / "sess.jsonl", records)
    return repo, projects, tmp_path / "out"


def write3(repo, projects, out, **kw) -> dict:
    api(projects, repo, out, accepted=False, **kw)
    record = load(out, kw.get("build_id", "b1"))
    validate_record(record)
    return record


def test_priced_record_has_an_integer_cost_and_validates(tmp_path, fixture_prices) -> None:
    repo, projects, out = priced_world(tmp_path, [("m-plain", NO_CACHE)])
    record = write3(repo, projects, out)
    assert record["schema"] == SCHEMA_SOURCED
    assert record["metrics"]["cost_micro_usd"] == 10 * 2 + 20 * 10
    assert type(record["metrics"]["cost_micro_usd"]) is int
    assert record["unpriced_models"] == []
    assert record["isolation"] == "tripwire-only"
    assert record["price_table_date"] == prices.SOURCE_DATE
    assert record["task"] == "t1" and record["arm"] == "pipeline"
    assert record["metrics"]["wall_seconds"] == 60


def test_float_cost_is_refused(tmp_path, fixture_prices) -> None:
    repo, projects, out = priced_world(tmp_path, [("m-plain", NO_CACHE)])
    record = write3(repo, projects, out)
    record["metrics"]["cost_micro_usd"] = 1.5
    with pytest.raises(ValueError):
        validate_record(record)


def test_v2_record_carrying_cost_is_refused_by_name() -> None:
    record = json.loads((FIXTURES / "record_v2.json").read_text(encoding="utf-8"))
    record["metrics"]["cost_micro_usd"] = 5
    with pytest.raises(ValueError, match="cost_micro_usd"):
        validate_record(record)


def test_one_priced_and_one_unlisted_model_gives_unpriced_model(tmp_path, fixture_prices) -> None:
    repo, projects, out = priced_world(tmp_path, [("m-plain", NO_CACHE), ("m-other", NO_CACHE)])
    record = write3(repo, projects, out)
    assert record["not_applicable"]["cost_micro_usd"] == reasons.UNPRICED_MODEL
    assert record["unpriced_models"] == ["m-other"]
    assert "cost_micro_usd" not in record["metrics"]


def test_cache_tokens_without_a_cache_rate_give_cache_rate_missing(
    tmp_path, fixture_prices
) -> None:
    repo, projects, out = priced_world(tmp_path, [("m-plain", None)])  # default usage has cache
    record = write3(repo, projects, out)
    assert record["not_applicable"]["cost_micro_usd"] == reasons.CACHE_RATE_MISSING
    assert record["unpriced_models"] == ["m-plain"]
    assert "cost_micro_usd" not in record["metrics"]


def test_cache_rates_present_price_the_cache_tokens(tmp_path, fixture_prices) -> None:
    repo, projects, out = priced_world(tmp_path, [("m-cached", None)])
    record = write3(repo, projects, out)
    # 10 x 2.00 + 20 x 10.00 + 30 x 2.5 + 40 x 0.2
    assert record["metrics"]["cost_micro_usd"] == 20 + 200 + 75 + 8


def test_unpriced_wins_over_cache_missing_and_ids_are_sorted(tmp_path, fixture_prices) -> None:
    repo, projects, out = priced_world(
        tmp_path, [("m-plain", None), ("a-unlisted", NO_CACHE), ("m-cached", NO_CACHE)]
    )
    record = write3(repo, projects, out)
    assert record["not_applicable"]["cost_micro_usd"] == reasons.UNPRICED_MODEL
    assert record["unpriced_models"] == ["a-unlisted", "m-plain"]


def test_empty_token_map_gives_a_reason_never_zero(tmp_path, fixture_prices) -> None:
    repo, projects, _out = priced_world(tmp_path, [("m-plain", NO_CACHE)])
    from tools.benchmark.record import build_record
    from tools.benchmark.transcripts import read_window

    result = read_window(projects, SINCE_DT, UNTIL_DT, str(repo))
    result.tokens_by_model = {}
    record = build_record(
        "b1",
        result,
        SINCE_DT,
        UNTIL_DT,
        False,
        task="t1",
        arm="pipeline",
        harness_source=dict(CLEAN_SOURCE),
    )
    assert record["not_applicable"]["cost_micro_usd"] == reasons.NO_ASSISTANT_RECORD_IN_WINDOW
    assert "cost_micro_usd" not in record["metrics"]
    validate_record(record)


def test_reader_reason_headline_is_kept_and_every_reader_metric(tmp_path, fixture_prices) -> None:
    repo, _projects, out = priced_world(tmp_path, [("m-plain", NO_CACHE)])
    broken = projects_with(tmp_path / "second", repo, extra_lines=["{broken"])
    record = write3(repo, broken, out)
    assert record["accepted"] is False
    assert record["not_applicable"]["human_turns_to_accept"] == reasons.LINES_SKIPPED
    assert record["not_applicable"]["cost_micro_usd"] == reasons.LINES_SKIPPED
    assert record["unpriced_models"] == []
    assert record["metrics"] == {}


def test_harness_reason_beats_not_accepted_and_reader_reason_beats_both(world) -> None:
    record = scored_record(world, accepted=False, acceptance={"reason": reasons.GUARD_FAULT})
    assert record["not_applicable"]["human_turns_to_accept"] == reasons.GUARD_FAULT
    tmp, repo, *_ = world
    broken = projects_with(tmp / "second", repo, extra_lines=["{broken"])
    out = tmp / "out2"
    api(broken, repo, out, accepted=False, acceptance={"reason": reasons.GUARD_FAULT})
    assert load(out)["not_applicable"]["human_turns_to_accept"] == reasons.LINES_SKIPPED


def test_scored_failing_run_is_harness_and_not_accepted(world) -> None:
    record = scored_record(
        world, accepted=False, acceptance=scored(passed=False, failed_ids=["test:aaaaaa"])
    )
    assert record["accepted_by"] == "harness" and record["accepted"] is False
    assert record["not_applicable"]["human_turns_to_accept"] == reasons.NOT_ACCEPTED
    validate_record(record)


def test_no_acceptance_is_accepted_by_none_with_acceptance_not_run(world) -> None:
    record = scored_record(world, accepted=False, acceptance=None)
    assert record["accepted_by"] == "none"
    assert record["not_applicable"]["human_turns_to_accept"] == reasons.ACCEPTANCE_NOT_RUN
    validate_record(record)
    bad = copy.deepcopy(record)
    bad["acceptance"] = {"reason": reasons.TIMEOUT}
    bad["score_trust"] = SCORE_TRUST_NONE
    with pytest.raises(ValueError):
        validate_record(bad)
    bad = copy.deepcopy(record)
    bad["metrics"]["human_turns_to_accept"] = 1
    del bad["not_applicable"]["human_turns_to_accept"]
    with pytest.raises(ValueError):
        validate_record(bad)


def test_accepted_by_other_strings_are_refused_under_v3(world) -> None:
    record = scored_record(world)
    for value in ("operator", "Harness", "", None, "operator-flag "):
        bad = copy.deepcopy(record)
        bad["accepted_by"] = value
        with pytest.raises(ValueError):
            validate_record(bad)


def test_operator_flag_is_never_accepted(world) -> None:
    record = scored_record(world, accepted=False, acceptance=None, accepted_by="operator-flag")
    assert record["accepted_by"] == "operator-flag"
    assert record["not_applicable"]["human_turns_to_accept"] == reasons.NOT_ACCEPTED
    validate_record(record)
    bad = copy.deepcopy(record)
    bad["accepted"] = True
    with pytest.raises(ValueError):
        validate_record(bad)
    accepted = scored_record(world)
    accepted["accepted_by"] = "operator-flag"
    with pytest.raises(ValueError):
        validate_record(accepted)
    _, repo, projects, out = world
    with pytest.raises(ValueError):
        api(projects, repo, out, accepted_by="operator-flag", build_id="b9")
    assert not (out / "b9.json").exists()


def test_isolation_other_than_tripwire_only_is_refused(world) -> None:
    record = scored_record(world)
    for value in ("none", "tripwire", "", None):
        bad = copy.deepcopy(record)
        bad["isolation"] = value
        with pytest.raises(ValueError):
            validate_record(bad)


def test_arm_outside_arms_is_refused(world) -> None:
    assert ARMS == ("pipeline", "unaided-request", "unaided-design")
    record = scored_record(world)
    for value in ("unaided", "Pipeline", "", None):
        bad = copy.deepcopy(record)
        bad["arm"] = value
        with pytest.raises(ValueError):
            validate_record(bad)
    _, repo, projects, out = world
    api(projects, repo, out, accepted=False, build_id="u1", arm="unaided-design")
    with pytest.raises(ValueError):
        api(projects, repo, out, accepted=False, build_id="u2", arm="unaided")


def test_task_with_a_path_character_is_refused(world) -> None:
    record = scored_record(world)
    for value in ("a/b", "a\\b", "..", "a..b", "", ".x", None):
        bad = copy.deepcopy(record)
        bad["task"] = value
        with pytest.raises(ValueError):
            validate_record(bad)
    _, repo, projects, out = world
    fresh = out / "fresh"
    with pytest.raises(ValueError):
        api(projects, repo, fresh, accepted=False, task="a/b")
    assert not fresh.exists()


def test_cost_present_with_unpriced_models_is_refused(tmp_path, fixture_prices) -> None:
    repo, projects, out = priced_world(tmp_path, [("m-plain", NO_CACHE)])
    record = write3(repo, projects, out)
    record["unpriced_models"] = ["m-other"]
    with pytest.raises(ValueError):
        validate_record(record)


def test_price_reason_with_empty_unpriced_models_is_refused(tmp_path, fixture_prices) -> None:
    repo, projects, out = priced_world(tmp_path, [("m-plain", None)])
    record = write3(repo, projects, out)
    record["unpriced_models"] = []
    with pytest.raises(ValueError):
        validate_record(record)


def test_unpriced_model_id_with_a_path_separator_or_home_path_is_refused(world) -> None:
    record = scored_record(world)
    for value in (["a/b"], ["/Users/someone/m"], [""], "m", [1]):
        bad = copy.deepcopy(record)
        bad["unpriced_models"] = value
        with pytest.raises(ValueError):
            validate_record(bad)


def test_v3_schema_keys_are_exact(world) -> None:
    record = scored_record(world)
    for key in ("task", "arm", "isolation", "unpriced_models", "price_table_date"):
        bad = copy.deepcopy(record)
        del bad[key]
        with pytest.raises(ValueError):
            validate_record(bad)
    bad = copy.deepcopy(record)
    bad["extra"] = 1
    with pytest.raises(ValueError):
        validate_record(bad)


def test_cli_requires_task_and_arm_and_writes_nothing(world) -> None:
    _, repo, projects, out = world
    for kw in ({"task": None}, {"arm": None}, {"task": None, "arm": None}):
        with pytest.raises(SystemExit) as exc:
            main(argv(projects, repo, out, **kw))
        assert exc.value.code != 0
        assert not out.exists()
    with pytest.raises(SystemExit):
        main(argv(projects, repo, out, arm="unaided"))
    assert not out.exists()


def test_cli_writes_a_v3_operator_flag_record(world) -> None:
    _, repo, projects, out = world
    assert main(argv(projects, repo, out, arm="unaided-request", task="login-form")) == 0
    record = load(out)
    assert record["schema"] == SCHEMA_SOURCED
    assert record["accepted_by"] == "operator-flag" and record["accepted"] is False
    assert record["arm"] == "unaided-request" and record["task"] == "login-form"
    assert "acceptance" not in record
    validate_record(record)


def test_wall_seconds_is_the_window_span_or_an_explicit_value(world) -> None:
    record = scored_record(world, accepted=False)
    assert record["metrics"]["wall_seconds"] == 180
    explicit = scored_record(world, accepted=False, wall_seconds=900)
    assert explicit["metrics"]["wall_seconds"] == 900


def test_caller_wall_seconds_never_overrides_a_window_void_reason(tmp_path, fixture_prices) -> None:
    repo, _projects, out = priced_world(tmp_path, [("m-plain", NO_CACHE)])
    broken = projects_with(tmp_path / "second", repo, extra_lines=["{broken"])
    record = write3(repo, broken, out, wall_seconds=900)
    assert record["not_applicable"]["wall_seconds"] == reasons.LINES_SKIPPED
    assert "wall_seconds" not in record["metrics"]


def test_seeded_defects_not_run_is_accepted_and_a_non_scoring_reason_is_refused(world) -> None:
    record = scored_record(world, seeded_defects=seeded())
    ok = copy.deepcopy(record)
    ok["seeded_defects"] = {"reason": reasons.SEEDED_DEFECTS_NOT_RUN}
    validate_record(ok)
    assert reasons.SEEDED_DEFECTS_NOT_RUN in reasons.SCORING_REASONS
    bad_reason = (
        next(r for r in reasons.ALL_REASONS if r not in reasons.SCORING_REASONS)
        if hasattr(reasons, "ALL_REASONS")
        else reasons.LINES_SKIPPED
    )
    assert bad_reason not in reasons.SCORING_REASONS
    bad = copy.deepcopy(record)
    bad["seeded_defects"] = {"reason": bad_reason}
    with pytest.raises(ValueError):
        validate_record(bad)


# ---- schema /5: harness_source and the dirty rule -----------------------------------------------

DIRTY_SOURCE = {"commit": "b" * 40, "dirty": True, "dirty_paths": ["tools/benchmark/harness.py"]}


def v5_fixture() -> dict:
    return fixture_record("record_v5_build.json")


def test_clean_v5_fixture_validates() -> None:
    validate_record(v5_fixture())


def test_v5_without_harness_source_is_refused() -> None:
    record = v5_fixture()
    del record["harness_source"]
    with pytest.raises(ValueError):
        validate_record(record)


def test_dirty_scored_write_is_untrusted_and_not_accepted(world) -> None:
    record = scored_record(world, harness_source=dict(DIRTY_SOURCE))
    assert record["accepted"] is False
    assert record["accepted_by"] == "untrusted" and record["score_trust"] == "untrusted-source"
    assert record["harness_source"] == DIRTY_SOURCE
    validate_record(record)


@pytest.mark.parametrize("field", ["accepted_by", "score_trust", "accepted"])
def test_hand_edited_dirty_record_claiming_trust_is_refused(world, field) -> None:
    record = scored_record(world, harness_source=dict(DIRTY_SOURCE))
    record[field] = {"accepted_by": "harness", "score_trust": "honest-builder", "accepted": True}[
        field
    ]
    with pytest.raises(ValueError):
        validate_record(record)


def test_untrusted_values_need_a_dirty_scored_v5() -> None:
    record = v5_fixture()
    record.update(accepted=False, accepted_by="untrusted", score_trust="untrusted-source")
    with pytest.raises(ValueError):  # clean source
        validate_record(record)


def test_v3_cannot_carry_harness_source_or_untrusted() -> None:
    record = fixture_record("record_v3.json")
    with pytest.raises(ValueError):
        validate_record(record | {"harness_source": dict(DIRTY_SOURCE)})
    record.update(accepted=False, accepted_by="untrusted", score_trust="untrusted-source")
    with pytest.raises(ValueError):
        validate_record(record)
    for name in ("record_v1.json", "record_v2.json", "record_v3.json", "record_v4_build.json"):
        validate_record(fixture_record(name))


@pytest.mark.parametrize(
    "source",
    [
        {"commit": "a" * 40, "dirty": True, "dirty_paths": []},
        {"commit": "a" * 40, "dirty": False, "dirty_paths": ["x.py"]},
        {"commit": "XYZ", "dirty": False, "dirty_paths": []},
        {"commit": "a" * 40, "dirty": True, "dirty_paths": ["../x"]},
        {"commit": "a" * 40, "dirty": True, "dirty_paths": ["/abs/x"]},
        {"commit": "a" * 40, "dirty": True, "dirty_paths": ["/Users/someone/x"]},
        {"commit": "a" * 40, "dirty": False},
    ],
)
def test_bad_harness_source_is_refused(source) -> None:
    record = v5_fixture()
    record["harness_source"] = source
    with pytest.raises(ValueError):
        validate_record(record)


def test_sentinel_dirty_paths_validate() -> None:
    for sentinel in ("<git unreadable>", "HEAD"):
        record = v5_fixture()
        record["harness_source"] = {"commit": "unknown", "dirty": True, "dirty_paths": [sentinel]}
        record.update(accepted=False, accepted_by="untrusted", score_trust="untrusted-source")
        validate_record(record)


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


@pytest.fixture
def source_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "srcrepo"
    for rel in (
        "tools/benchmark/harness.py",
        "tools/benchmark/tasks/t1/spec.md",
        "tools/benchmark/tests/test_x.py",
        "tools/benchmark/records/r.json",
        "pyproject.toml",
    ):
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text("x\n", encoding="utf-8")
    _git(repo, "init", "-q")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "add", "-A", "-f")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init")
    return repo


def test_checkout_source_clean(source_repo) -> None:
    got = checkout_source(source_repo)
    assert got["dirty"] is False and got["dirty_paths"] == []
    assert re.fullmatch(r"[0-9a-f]{40}", got["commit"])


def test_checkout_source_modified_and_untracked_in_scope(source_repo) -> None:
    (source_repo / "tools/benchmark/harness.py").write_text("y\n", encoding="utf-8")
    (source_repo / "tools/benchmark/tasks/t1/new.py").write_text("z\n", encoding="utf-8")
    got = checkout_source(source_repo)
    assert got["dirty"] is True
    assert got["dirty_paths"] == [
        "tools/benchmark/harness.py",
        "tools/benchmark/tasks/t1/new.py",
    ]


def test_checkout_source_out_of_scope_stays_clean(source_repo) -> None:
    (source_repo / "tools/benchmark/tests/test_x.py").write_text("y\n", encoding="utf-8")
    (source_repo / "tools/benchmark/records/r.json").write_text("y\n", encoding="utf-8")
    (source_repo / "README.md").write_text("y\n", encoding="utf-8")
    assert checkout_source(source_repo)["dirty"] is False


def test_checkout_source_does_not_depend_on_cwd(source_repo, monkeypatch) -> None:
    (source_repo / "tools/benchmark/harness.py").write_text("y\n", encoding="utf-8")
    (source_repo / "tools/benchmark/tests/test_x.py").write_text("y\n", encoding="utf-8")
    monkeypatch.chdir(source_repo / "tools" / "benchmark")
    got = checkout_source(source_repo)
    assert got["dirty_paths"] == ["tools/benchmark/harness.py"]  # tests/ not matched by glob


def test_checkout_source_without_git_is_unknown_and_dirty(tmp_path) -> None:
    got = checkout_source(tmp_path / "nope")
    assert got == {"commit": "unknown", "dirty": True, "dirty_paths": ["<git unreadable>"]}
    record = v5_fixture()
    record["harness_source"] = got
    record.update(accepted=False, accepted_by="untrusted", score_trust="untrusted-source")
    validate_record(record)


def test_default_harness_source_reads_the_checkout(world, monkeypatch) -> None:
    from tools.benchmark import record as record_module

    seen = {}

    def fake(*a, **k):
        seen["called"] = True
        return dict(DIRTY_SOURCE)

    monkeypatch.setattr(record_module, "checkout_source", fake)
    _, repo, projects, out = world
    write_record(
        "b9",
        projects,
        str(repo),
        SINCE_DT,
        UNTIL_DT,
        True,
        out,
        acceptance=scored(),
        task="t1",
        arm="pipeline",
    )
    assert seen and load(out, "b9")["harness_source"] == DIRTY_SOURCE


def test_combine_sources() -> None:
    clean_a = {"commit": "a" * 40, "dirty": False, "dirty_paths": []}
    clean_b = {"commit": "b" * 40, "dirty": False, "dirty_paths": []}
    dirty = {"commit": "a" * 40, "dirty": True, "dirty_paths": ["pyproject.toml"]}
    assert combine_sources(clean_a, clean_a)["dirty"] is False
    assert combine_sources(clean_a, clean_b) == {
        "commit": "a" * 40,
        "dirty": True,
        "dirty_paths": ["HEAD"],
    }
    assert combine_sources(clean_a, dirty)["dirty_paths"] == ["pyproject.toml"]
