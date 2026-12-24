"""Reader tests. Every transcript is synthetic, written into a temp directory."""

from __future__ import annotations

import inspect
import os
from datetime import datetime
from pathlib import Path

import pytest

from tools.benchmark import reasons
from tools.benchmark.tests.helpers import (
    CWD,
    SINCE,
    UNTIL,
    USAGE,
    assistant,
    tool_result,
    user,
    write_jsonl,
)
from tools.benchmark.transcripts import read_window

FIXTURES = Path(__file__).parent / "fixtures"
TOKEN_FIELDS = (
    "input_tokens",
    "output_tokens",
    "cache_creation_tokens",
    "cache_read_tokens",
)
ALL_FIELDS = ("human_turns", "calls", *TOKEN_FIELDS)


@pytest.fixture
def projects(tmp_path: Path) -> Path:
    path = tmp_path / "projects"
    path.mkdir()
    return path


def main_file(projects: Path, name: str = "sess.jsonl") -> Path:
    return projects / "proj" / name


def run(projects: Path, cwd: str = CWD, since=SINCE, until=UNTIL):
    return read_window(projects, since, until, cwd)


def assert_all(result, reason: str) -> None:
    for field in ALL_FIELDS:
        assert getattr(result, field) == reason, field


def test_reasons_equal_their_own_names() -> None:
    constants = {
        name: value
        for name, value in vars(reasons).items()
        if name.isupper() and isinstance(value, str)
    }
    assert len(constants) == 26  # phase 1: 9, phase 2 step 5: 12, phase 3 slice A1: 4, phase 4: 1
    for name, value in constants.items():
        assert value == name
    assert set(constants.values()) == reasons.ALL_REASONS


def test_hand_written_fixture_reads(projects: Path) -> None:
    result = read_window(FIXTURES / "basic", SINCE, UNTIL, CWD)
    assert result.human_turns == 2
    assert result.calls == 2
    assert result.input_tokens == 20
    assert result.output_tokens == 40
    assert result.cache_creation_tokens == 60
    assert result.cache_read_tokens == 80
    assert result.sessions == 1
    assert result.cwd_count == 1


def test_plain_user_records_are_human_turns_and_tool_results_are_not(projects: Path) -> None:
    write_jsonl(
        main_file(projects),
        [
            user("build it", 1),
            assistant("m1", 2, tool_use=("t1", "Bash")),
            tool_result("t1", 3),
            assistant("m2", 4),
        ],
    )
    result = run(projects)
    assert result.human_turns == 1
    assert result.calls == 2
    assert result.tool_results_unresolved == 0


def test_question_dialog_answer_is_one_human_turn(projects: Path) -> None:
    write_jsonl(
        main_file(projects),
        [
            user("build it", 1),
            assistant("m1", 2, tool_use=("q1", "AskUserQuestion")),
            tool_result("q1", 3),
        ],
    )
    assert run(projects).human_turns == 2


def test_dialog_answer_whose_tool_use_precedes_the_window(projects: Path) -> None:
    write_jsonl(
        main_file(projects),
        [
            assistant("m0", 55, hour=9, tool_use=("q1", "AskUserQuestion")),
            tool_result("q1", 3),
            assistant("m1", 4),
        ],
    )
    result = run(projects)
    assert result.human_turns == 1
    assert result.tool_results_unresolved == 0


def test_unresolved_tool_result_is_counted_and_named(projects: Path) -> None:
    write_jsonl(
        main_file(projects),
        [user("go", 1), assistant("m1", 2), tool_result("nowhere", 3)],
    )
    result = run(projects)
    assert result.tool_results_unresolved == 1
    assert result.human_turns == reasons.TOOL_USE_UNRESOLVED
    assert result.calls == 1
    assert result.input_tokens == USAGE["input_tokens"]


def test_meta_and_compact_summary_records_are_not_counted(projects: Path) -> None:
    write_jsonl(
        main_file(projects),
        [
            user("real", 1),
            user("meta", 2, isMeta=True),
            user("summary", 3, isCompactSummary=True),
            assistant("m1", 4),
        ],
    )
    assert run(projects).human_turns == 1


def test_record_outside_the_window_is_excluded(projects: Path) -> None:
    early = user("before the window", 1)
    early["timestamp"] = "2026-12-10T09:59:59Z"
    late = user("after the window", 1)
    late["timestamp"] = "2026-12-10T11:00:01Z"
    write_jsonl(
        main_file(projects),
        [user("inside", 1), early, late, assistant("m1", 2), assistant("m2", 1, hour=11)],
    )
    result = run(projects)
    assert result.human_turns == 1
    assert result.calls == 1


def test_window_bounds_are_inclusive(projects: Path) -> None:
    start = user("at since", 0)
    end = user("at until", 0)
    end["timestamp"] = "2026-12-10T11:00:00Z"
    write_jsonl(main_file(projects), [start, end, assistant("m1", 1)])
    assert run(projects).human_turns == 2


def test_sibling_prefix_excluded_and_subdirectory_included(projects: Path) -> None:
    write_jsonl(
        main_file(projects),
        [
            user("app", 1, cwd="/work/app"),
            user("sibling", 2, cwd="/work/app2"),
            user("sub", 3, cwd="/work/app/server"),
            assistant("m1", 4),
        ],
    )
    result = run(projects)
    assert result.human_turns == 2
    assert result.cwd_count == 2


def test_trailing_separator_matches_the_same_records(projects: Path) -> None:
    write_jsonl(
        main_file(projects),
        [user("app", 1), user("sub", 2, cwd="/work/app/server"), assistant("m1", 3)],
    )
    assert run(projects, cwd="/work/app/") == run(projects, cwd="/work/app")


def test_two_subdirectories_give_cwd_count_two(projects: Path) -> None:
    write_jsonl(
        main_file(projects),
        [
            user("a", 1, cwd="/work/app/a"),
            user("b", 2, cwd="/work/app/b"),
            assistant("m1", 3, cwd="/work/app/a"),
        ],
    )
    assert run(projects).cwd_count == 2


def test_subagent_file_is_summed_in_but_adds_no_human_turn(projects: Path) -> None:
    write_jsonl(
        main_file(projects),
        [user("go", 1), assistant("m1", 2)],
    )
    write_jsonl(
        projects / "proj" / "sess" / "subagents" / "agent-1.jsonl",
        [
            user("dispatch prompt", 2),
            assistant("sa1", 3),
            assistant("sa2", 4),
            assistant("sa3", 5, hour=12),  # outside the window
        ],
    )
    result = run(projects)
    assert result.human_turns == 1
    assert result.calls == 3
    assert result.input_tokens == 30
    assert result.output_tokens == 60
    assert result.cache_creation_tokens == 90
    assert result.cache_read_tokens == 120


def test_malformed_line_in_matched_file_blocks_every_value(projects: Path) -> None:
    write_jsonl(
        main_file(projects),
        [user("go", 1), assistant("m1", 2)],
        raw_lines=["{not json"],
    )
    result = run(projects)
    assert result.lines_skipped == 1
    assert_all(result, reasons.LINES_SKIPPED)


def test_non_object_line_counts_as_malformed(projects: Path) -> None:
    write_jsonl(main_file(projects), [user("go", 1), assistant("m1", 2)], raw_lines=["[1, 2]"])
    result = run(projects)
    assert result.lines_skipped == 1
    assert_all(result, reasons.LINES_SKIPPED)


def test_non_string_cwd_counts_as_malformed(projects: Path) -> None:
    bad = user("x", 3)
    bad["cwd"] = 7
    write_jsonl(main_file(projects), [user("go", 1), assistant("m1", 2), bad])
    assert run(projects).lines_skipped == 1


def test_malformed_line_in_unmatched_file_is_not_counted(projects: Path) -> None:
    write_jsonl(main_file(projects), [user("go", 1), assistant("m1", 2)])
    write_jsonl(
        main_file(projects, "other.jsonl"),
        [user("elsewhere", 1, cwd="/other/place")],
        raw_lines=["{not json"],
    )
    result = run(projects)
    assert result.lines_skipped == 0
    assert result.human_turns == 1


def test_user_record_without_timestamp_is_malformed(projects: Path) -> None:
    bad = user("no stamp", 3)
    del bad["timestamp"]
    write_jsonl(main_file(projects), [user("go", 1), assistant("m1", 2), bad])
    assert run(projects).lines_skipped == 1


def test_unparseable_and_naive_timestamps_are_malformed(projects: Path) -> None:
    junk = user("junk", 3)
    junk["timestamp"] = "yesterday"
    naive = user("naive", 4)
    naive["timestamp"] = "2026-12-10T10:04:00"
    write_jsonl(main_file(projects), [user("go", 1), assistant("m1", 2), junk, naive])
    assert run(projects).lines_skipped == 2


def test_assistant_record_without_cwd_gives_cwd_missing(projects: Path) -> None:
    write_jsonl(
        main_file(projects),
        [user("go", 1), assistant("m1", 2), assistant("m2", 3, cwd=None)],
    )
    result = run(projects)
    assert result.records_without_cwd == 1
    assert_all(result, reasons.CWD_MISSING)


def test_missing_projects_dir_raises(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        read_window(tmp_path / "nope", SINCE, UNTIL, CWD)


@pytest.mark.parametrize("bad", ["", "app", "~/app"])
def test_bad_cwd_raises(projects: Path, bad: str) -> None:
    with pytest.raises(ValueError):
        run(projects, cwd=bad)


def test_naive_since_and_until_raise(projects: Path) -> None:
    naive = datetime(2026, 12, 10, 10, 0)
    with pytest.raises(ValueError):
        run(projects, since=naive)
    with pytest.raises(ValueError):
        run(projects, until=naive)


def test_since_after_until_raises(projects: Path) -> None:
    with pytest.raises(ValueError):
        run(projects, since=UNTIL, until=SINCE)


def test_zero_match_window_is_no_matching_records_not_zero(projects: Path) -> None:
    write_jsonl(main_file(projects), [user("elsewhere", 1, cwd="/other/place")])
    result = run(projects)
    assert_all(result, reasons.NO_MATCHING_RECORDS)
    assert result.first_timestamp is None
    assert result.last_timestamp is None


def test_assistant_only_window_has_no_human_turn_but_int_tokens(projects: Path) -> None:
    write_jsonl(main_file(projects), [assistant("m1", 1), assistant("m2", 2)])
    result = run(projects)
    assert result.human_turns == reasons.NO_HUMAN_TURN_IN_WINDOW
    assert result.calls == 2
    for field in TOKEN_FIELDS:
        assert isinstance(getattr(result, field), int)


@pytest.mark.parametrize(
    "missing",
    [
        "input_tokens",
        "output_tokens",
        "cache_creation_input_tokens",
        "cache_read_input_tokens",
    ],
)
def test_missing_token_key_gives_usage_fields_missing(projects: Path, missing: str) -> None:
    usage = {k: v for k, v in USAGE.items() if k != missing}
    write_jsonl(main_file(projects), [user("go", 1), assistant("m1", 2, usage=usage)])
    result = run(projects)
    for field in TOKEN_FIELDS:
        assert getattr(result, field) == reasons.USAGE_FIELDS_MISSING
    assert result.human_turns == 1
    assert result.calls == 1


@pytest.mark.parametrize("bad", [None, "12", 1.5, True, -1])
def test_non_integer_token_value_gives_usage_fields_missing(projects: Path, bad) -> None:
    usage = dict(USAGE, output_tokens=bad)
    write_jsonl(main_file(projects), [user("go", 1), assistant("m1", 2, usage=usage)])
    result = run(projects)
    for field in TOKEN_FIELDS:
        assert getattr(result, field) == reasons.USAGE_FIELDS_MISSING


def test_absent_usage_gives_usage_fields_missing(projects: Path) -> None:
    write_jsonl(main_file(projects), [user("go", 1), assistant("m1", 2, usage=None)])
    assert run(projects).input_tokens == reasons.USAGE_FIELDS_MISSING


def test_offset_timestamp_is_placed_by_utc_time(projects: Path) -> None:
    inside = user("inside", 1)
    inside["timestamp"] = "2026-12-10T12:30:00+02:00"  # 10:30 UTC
    outside = user("outside", 1)
    outside["timestamp"] = "2026-12-10T10:30:00+02:00"  # 08:30 UTC
    write_jsonl(main_file(projects), [inside, outside, assistant("m1", 2)])
    result = run(projects)
    assert result.human_turns == 1
    assert result.first_timestamp == "2026-12-10T10:02:00+00:00"
    assert result.last_timestamp == "2026-12-10T10:30:00+00:00"


def test_one_call_written_as_three_records_counts_once(projects: Path) -> None:
    write_jsonl(
        main_file(projects),
        [user("go", 1), assistant("m1", 2), assistant("m1", 3), assistant("m1", 4)],
    )
    result = run(projects)
    assert result.calls == 1
    assert result.input_tokens == USAGE["input_tokens"]
    assert result.output_tokens == USAGE["output_tokens"]
    assert result.cache_creation_tokens == USAGE["cache_creation_input_tokens"]
    assert result.cache_read_tokens == USAGE["cache_read_input_tokens"]


def test_assistant_record_without_message_id_is_its_own_call(projects: Path) -> None:
    write_jsonl(
        main_file(projects),
        [user("go", 1), assistant(None, 2), assistant(None, 3)],
    )
    assert run(projects).calls == 2


def test_human_turns_with_no_assistant_record(projects: Path) -> None:
    write_jsonl(main_file(projects), [user("a", 1), user("b", 2), user("c", 3)])
    result = run(projects)
    assert result.human_turns == 3
    for field in ("calls", *TOKEN_FIELDS):
        assert getattr(result, field) == reasons.NO_ASSISTANT_RECORD_IN_WINDOW


def test_two_session_ids_give_session_count_two(projects: Path) -> None:
    write_jsonl(
        main_file(projects),
        [user("a", 1, session="s1"), user("b", 2, session="s2"), assistant("m1", 3)],
    )
    result = run(projects)
    assert result.sessions == 2
    assert result.session_ids == ("s1", "s2")


def test_first_and_last_timestamps_are_reported(projects: Path) -> None:
    write_jsonl(main_file(projects), [user("a", 7), assistant("m1", 9), user("b", 3)])
    result = run(projects)
    assert result.first_timestamp == "2026-12-10T10:03:00+00:00"
    assert result.last_timestamp == "2026-12-10T10:09:00+00:00"


def test_reader_has_no_literal_projects_path() -> None:
    from tools.benchmark import transcripts

    source = inspect.getsource(transcripts)
    assert ".claude" not in source


def test_unreadable_file_is_a_named_reason_for_every_metric(
    projects: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_jsonl(main_file(projects), [user("hi"), assistant("m1")])
    bad = main_file(projects, "bad.jsonl")
    bad.write_text("", encoding="utf-8")
    real = Path.read_text

    def fake(self: Path, *args, **kwargs):
        if self.name == "bad.jsonl":
            raise OSError("denied")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", fake)
    result = run(projects)
    assert result.files_unreadable == 1
    assert_all(result, reasons.FILE_UNREADABLE)


def test_directory_named_like_a_transcript_is_unreadable(projects: Path) -> None:
    (projects / "proj" / "x.jsonl").mkdir(parents=True)
    result = run(projects)
    assert result.files_unreadable == 1
    assert_all(result, reasons.FILE_UNREADABLE)


@pytest.mark.skipif(os.geteuid() == 0, reason="root can list any directory")
def test_unlistable_subdirectory_is_unreadable(projects: Path) -> None:
    write_jsonl(main_file(projects), [user("hi"), assistant("m1")])
    hidden = projects / "locked"
    write_jsonl(hidden / "inner.jsonl", [user("hi"), assistant("m2")])
    hidden.chmod(0o000)
    try:
        result = run(projects)
    finally:
        hidden.chmod(0o700)
    assert result.files_unreadable == 1
    assert_all(result, reasons.FILE_UNREADABLE)


@pytest.mark.parametrize("cwd", ["/", "//"])
def test_root_cwd_is_refused(projects: Path, cwd: str) -> None:
    with pytest.raises(ValueError, match="filesystem root"):
        run(projects, cwd=cwd)


def _set_mtime(path: Path, when: datetime) -> None:
    os.utime(path, (when.timestamp(), when.timestamp()))


def test_file_last_written_before_the_window_is_skipped_unread(projects: Path) -> None:
    fresh = write_jsonl(main_file(projects), [user("fresh", 1), assistant("m1", 2)])
    stale = write_jsonl(
        main_file(projects, "old.jsonl"),
        [user("stale", 3, session="s2")],
        raw_lines=["{not json"],
    )
    _set_mtime(fresh, UNTIL)
    _set_mtime(stale, datetime.fromtimestamp(SINCE.timestamp() - 1, tz=SINCE.tzinfo))
    result = run(projects)
    assert result.human_turns == 1
    assert result.sessions == 1
    assert result.lines_skipped == 0


def test_file_written_at_or_after_since_is_read(projects: Path) -> None:
    path = write_jsonl(main_file(projects), [user("inside", 1)])
    _set_mtime(path, SINCE)
    assert run(projects).human_turns == 1


def test_session_ids_are_sorted_distinct_and_leave_the_other_fields_alone(projects: Path) -> None:
    write_jsonl(
        main_file(projects),
        [
            user("a", 1, session="zeta"),
            assistant("m1", 2, session="alpha"),
            assistant("m2", 3, session="zeta"),
            user("elsewhere", 4, cwd="/other/place", session="outside"),
        ],
    )
    result = run(projects)
    assert result.session_ids == ("alpha", "zeta")
    assert result.sessions == 2
    assert result.human_turns == 1
    assert result.calls == 2


def test_session_ids_empty_when_nothing_matches(projects: Path) -> None:
    write_jsonl(main_file(projects), [user("elsewhere", 1, cwd="/other/place")])
    result = run(projects)
    assert result.session_ids == ()
    assert result.sessions == 0


# ---- phase 3 slice A1: per-model token totals ----------------------------------------------


def test_tokens_by_model_two_models_sum_to_the_totals(projects: Path) -> None:
    write_jsonl(
        main_file(projects),
        [
            user("go", 1),
            assistant("m1", 2, model="model-a"),
            assistant("m2", 3, model="model-b"),
            assistant("m3", 4, model="model-a"),
        ],
    )
    result = run(projects)
    by_model = result.tokens_by_model
    assert isinstance(by_model, dict)
    assert set(by_model) == {"model-a", "model-b"}
    assert by_model["model-a"]["input_tokens"] == 20
    assert by_model["model-b"]["input_tokens"] == 10
    for name in TOKEN_FIELDS:
        assert sum(m[name] for m in by_model.values()) == getattr(result, name)


def test_tokens_by_model_repeated_message_id_counts_once(projects: Path) -> None:
    write_jsonl(
        main_file(projects),
        [user("go", 1), assistant("m1", 2, model="model-a"), assistant("m1", 3, model="model-a")],
    )
    result = run(projects)
    assert result.tokens_by_model == {
        "model-a": {
            "input_tokens": 10,
            "output_tokens": 20,
            "cache_creation_tokens": 30,
            "cache_read_tokens": 40,
        }
    }


def test_tokens_by_model_no_model_id_lands_under_unknown(projects: Path) -> None:
    write_jsonl(main_file(projects), [user("go", 1), assistant("m1", 2)])
    by_model = run(projects).tokens_by_model
    assert isinstance(by_model, dict)
    assert set(by_model) == {"unknown"}


def test_tokens_by_model_malformed_line_gives_lines_skipped(projects: Path) -> None:
    write_jsonl(
        main_file(projects),
        [user("go", 1), assistant("m1", 2, model="model-a")],
        raw_lines=["{broken"],
    )
    assert run(projects).tokens_by_model == reasons.LINES_SKIPPED


def test_tokens_by_model_missing_token_key_gives_usage_fields_missing(projects: Path) -> None:
    bad = {"input_tokens": 1, "output_tokens": 1, "cache_creation_input_tokens": 1}
    write_jsonl(
        main_file(projects),
        [user("go", 1), assistant("m1", 2, model="model-a", usage=bad)],
    )
    assert run(projects).tokens_by_model == reasons.USAGE_FIELDS_MISSING


def test_tokens_by_model_no_assistant_record(projects: Path) -> None:
    write_jsonl(main_file(projects), [user("go", 1)])
    assert run(projects).tokens_by_model == reasons.NO_ASSISTANT_RECORD_IN_WINDOW


def test_tokens_by_model_no_matching_records(projects: Path) -> None:
    write_jsonl(main_file(projects), [user("go", 1, cwd="/other/place")])
    assert run(projects).tokens_by_model == reasons.NO_MATCHING_RECORDS
