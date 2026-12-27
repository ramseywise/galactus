"""Per-arm table tests. Records and ledgers are synthetic and live in temp directories."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from tools.benchmark import build, reasons, table
from tools.benchmark.record import validate_record
from tools.benchmark.tests.build_helpers import Tty, make_env

SEEDED_ALL = {
    "caught": 3,
    "n": 4,
    "by_dimension": {},
    "unmatched": {},
    "missed_ids": ["seed:aaaaaa"],
}
SEEDED_NONE = {
    "caught": 0,
    "n": 2,
    "by_dimension": {},
    "unmatched": {},
    "missed_ids": ["seed:aaaaaa", "seed:bbbbbb"],
}
PASSED = {"passed": True, "n": 3, "canary": "clean", "failed_ids": [], "guard_checked": 1}
WINDOW = {
    "first_timestamp": "2026-12-10T10:01:00+00:00",
    "last_timestamp": "2026-12-10T10:09:00+00:00",
    "sessions": 1,
    "cwd_count": 1,
    "lines_skipped": 0,
    "files_unreadable": 0,
    "records_without_cwd": 0,
    "tool_results_unresolved": 0,
}
GOOD_METRICS = {
    "human_turns_to_accept": 2,
    "calls": 5,
    "input_tokens": 10,
    "output_tokens": 20,
    "cache_creation_tokens": 0,
    "cache_read_tokens": 0,
    "cost_micro_usd": 123_000,
    "wall_seconds": 480,
}


def make_record(build_id: str = "b1", task: str = "t1", arm: str = "pipeline", **over: Any) -> dict:
    record: dict[str, Any] = {
        "schema": "benchmark-record/3",
        "build_id": build_id,
        "since": "2026-12-10T10:00:00+00:00",
        "until": "2026-12-10T11:00:00+00:00",
        "window": copy.deepcopy(WINDOW),
        "accepted": True,
        "accepted_by": "harness",
        "headline_metric": "human_turns_to_accept",
        "metrics": dict(GOOD_METRICS),
        "not_applicable": {},
        "score_trust": "honest-builder",
        "task": task,
        "arm": arm,
        "isolation": "tripwire-only",
        "unpriced_models": [],
        "price_table_date": "2026-10-06",
        "acceptance": dict(PASSED),
        "seeded_defects": copy.deepcopy(SEEDED_ALL),
    }
    record.update(over)
    for key in [k for k, v in record.items() if v is None]:
        del record[key]
    validate_record(record)
    return record


def reader_reason_record(build_id: str, reason: str) -> dict:
    names = list(GOOD_METRICS)
    window = copy.deepcopy(WINDOW) | {"lines_skipped": 2, "records_without_cwd": 3}
    return make_record(
        build_id,
        accepted=False,
        metrics={},
        not_applicable=dict.fromkeys(names, reason),
        window=window,
        acceptance={"reason": reasons.GUARD_NOT_ARMED},
        score_trust="not-scored",
        seeded_defects={"reason": reasons.SEEDED_DEFECTS_NOT_RUN},
    )


def guard_not_armed_record(build_id: str = "g1") -> dict:
    metrics = dict(GOOD_METRICS)
    del metrics["human_turns_to_accept"]
    return make_record(
        build_id,
        accepted=False,
        metrics=metrics,
        not_applicable={"human_turns_to_accept": reasons.GUARD_NOT_ARMED},
        acceptance={"reason": reasons.GUARD_NOT_ARMED},
        score_trust="not-scored",
        seeded_defects={"reason": reasons.GUARD_NOT_ARMED},
    )


def operator_flag_record(build_id: str = "o1") -> dict:
    metrics = dict(GOOD_METRICS)
    del metrics["human_turns_to_accept"]
    record = make_record(
        build_id,
        accepted=False,
        accepted_by="operator-flag",
        metrics=metrics,
        not_applicable={"human_turns_to_accept": reasons.NOT_ACCEPTED},
        score_trust="not-scored",
        acceptance=None,
        seeded_defects=None,
    )
    return record


def none_record(build_id: str = "n1") -> dict:
    metrics = dict(GOOD_METRICS)
    del metrics["human_turns_to_accept"]
    return make_record(
        build_id,
        accepted=False,
        accepted_by="none",
        metrics=metrics,
        not_applicable={"human_turns_to_accept": reasons.ACCEPTANCE_NOT_RUN},
        score_trust="not-scored",
        acceptance=None,
        seeded_defects=None,
    )


def dump(folder: Path, *records: dict) -> Path:
    folder.mkdir(exist_ok=True)
    for record in records:
        (folder / f"{record['build_id']}.json").write_text(json.dumps(record), encoding="utf-8")
    return folder


@pytest.fixture
def env(tmp_path, monkeypatch):
    return make_env(tmp_path, monkeypatch)


def run_table(capsys, records: Path, state: Path | None) -> tuple[int, str]:
    argv = ["--records-dir", str(records)]
    if state is not None:
        argv += ["--state-dir", str(state)]
    code = table.main(argv)
    out = capsys.readouterr()
    return code, out.out + out.err


def _line(out: str, needle: str) -> str:
    return next(x for x in out.splitlines() if needle in x)


# ---- rows -----------------------------------------------------------------------------------


@pytest.mark.parametrize("reason", [reasons.LINES_SKIPPED, reasons.CWD_MISSING])
def test_reader_reason_fixtures_render_reason_and_keep_row(env, capsys, reason):
    folder = dump(env.records, make_record("ok1"), reader_reason_record("bad1", reason))
    _, out = run_table(capsys, folder, env.state)
    row = _line(out, "bad1 |")
    assert row.count(reason) >= 6  # every reader-derived cell, including cost and wall
    assert "lines_skipped=2 records_without_cwd=3" in row
    assert "-- task t1, arm pipeline, n = 2" in out  # the bad row stays in n
    assert "ok1 |" in out


def test_operator_flag_marked_and_excluded(env, capsys):
    folder = dump(env.records, make_record("ok1"), operator_flag_record("o1"))
    _, out = run_table(capsys, folder, env.state)
    row = _line(out, "o1 |")
    assert "[operator-flag: excluded]" in row
    assert "-- task t1, arm pipeline, n = 1" in out
    assert "operator-flag records: 1" in out


def test_no_uncomputable_cell_blank_or_zero(env, capsys):
    folder = dump(
        env.records,
        reader_reason_record("bad1", reasons.LINES_SKIPPED),
        guard_not_armed_record("g1"),
        make_record("ok1", seeded_defects={"reason": reasons.SEEDED_DEFECTS_NOT_RUN}),
    )
    _, out = run_table(capsys, folder, env.state)
    for build_id in ("bad1", "g1", "ok1"):
        cells = [c.strip() for c in _line(out, f"{build_id} |").split(" | ")]
        assert all(cells), cells
        assert "0" not in cells  # an uncomputable value is a reason, never a bare 0
        assert "0.000000 USD" not in cells
    row = _line(out, "bad1 |")
    assert row.split(" | ")[1].strip() == reasons.LINES_SKIPPED


def test_caught_zero_is_marked(env, capsys):
    folder = dump(env.records, make_record("z1", seeded_defects=copy.deepcopy(SEEDED_NONE)))
    _, out = run_table(capsys, folder, env.state)
    assert "0 (reviewer may have read nothing) of 2" in out


def test_invalid_record_listed_with_reason(env, capsys):
    folder = dump(env.records, make_record("ok1"))
    broken = make_record("bad2")
    broken["metrics"]["calls"] = -1
    (folder / "bad2.json").write_text(json.dumps(broken), encoding="utf-8")
    (folder / "junk.json").write_text("{nope", encoding="utf-8")
    code, out = run_table(capsys, folder, env.state)
    assert code != 0
    assert "invalid record bad2:" in out
    assert "non-negative integer" in out
    assert "invalid record junk: not readable as JSON" in out
    assert "ok1 |" in out


def test_two_records_for_one_cell_both_appear(env, capsys):
    folder = dump(env.records, make_record("b1"), make_record("b1-r2"))
    _, out = run_table(capsys, folder, env.state)
    assert "b1 |" in out
    assert "b1-r2 |" in out
    assert "-- task t1, arm pipeline, n = 2" in out


def test_unaided_arms_sit_on_separate_rows(env, capsys):
    folder = dump(
        env.records,
        make_record("a1", arm="unaided-request"),
        make_record("a2", arm="unaided-design"),
    )
    _, out = run_table(capsys, folder, env.state)
    assert "-- task t1, arm unaided-request, n = 1" in out
    assert "-- task t1, arm unaided-design, n = 1" in out


def test_guard_not_armed_record_is_not_shown_or_counted_as_accepted(env, capsys):
    folder = dump(
        env.records,
        guard_not_armed_record("g1"),
        operator_flag_record("o1"),
        none_record("n1"),
        make_record("ok1"),
    )
    _, out = run_table(capsys, folder, env.state)
    guard = _line(out, "g1 |").split(" | ")
    assert guard[2].strip() == reasons.GUARD_NOT_ARMED
    assert "accepted" not in guard[2].replace("not accepted", "")
    for build_id in ("o1", "n1"):
        cell = _line(out, f"{build_id} |").split(" | ")[2]
        assert cell.strip().startswith("not accepted")
        assert "accepted" not in cell.replace("not accepted", "")
    # a pre-/5 harness acceptance does not read as provenance-checked
    assert _line(out, "ok1 |").split(" | ")[2].strip() == "accepted (source not recorded)"
    # the one helper agrees
    assert [build.is_accepted(r) for r in (guard_not_armed_record(), operator_flag_record())] == [
        False,
        False,
    ]
    assert build.is_accepted(make_record("ok1"))
    for line in out.splitlines():
        assert "| harness |" not in line


def test_empty_records_dir_prints_zero_records_line(env, capsys, tmp_path):
    empty = tmp_path / "recs-empty"
    empty.mkdir()
    code, out = run_table(capsys, empty, env.state)
    assert "0 records in recs-empty" in out
    assert str(tmp_path) not in out
    assert table.HEADER not in out
    assert code != 0
    assert table.N1_LINE in out  # the footer is still printed


def test_missing_records_dir_prints_zero_records_line(env, capsys, tmp_path):
    code, out = run_table(capsys, tmp_path / "recs-absent", env.state)
    assert "0 records in recs-absent" in out
    assert str(tmp_path) not in out
    assert table.HEADER not in out
    assert code != 0


# ---- footer ---------------------------------------------------------------------------------


def test_footer_has_n1_isolation_abort_count_and_review_line(env, capsys):
    env.build_through_end("b1")
    assert env.abort("b1", "fixture reason")[0] == 0
    folder = dump(env.records, make_record("ok1"))
    _, out = run_table(capsys, folder, env.state)
    assert "n = 1 per cell: direction, not a rate" in out
    assert "isolation: tripwire-only" in out
    assert build.REVIEW_LINE in out
    assert "aborts: 1" in out


def test_footer_has_pricing_limits_line(env, capsys):
    _, out = run_table(capsys, dump(env.records, make_record("ok1")), env.state)
    assert build.PRICING_LIMITS_LINE in out


def test_missing_ledger_prints_reason_not_zero(env, capsys):
    (env.state / "ledger.jsonl").unlink()
    _, out = run_table(capsys, dump(env.records, make_record("ok1")), env.state)
    assert "LEDGER_NOT_FOUND" in out
    assert "counted" not in out.replace("'counted'", "")


def test_zero_byte_ledger_prints_reason_not_counted_zero(env, capsys):
    (env.state / "ledger.jsonl").write_bytes(b"")
    _, out = run_table(capsys, dump(env.records, make_record("ok1")), env.state)
    assert "LEDGER_UNREADABLE" in out
    assert "counted 0" not in out


def test_headerless_ledger_prints_reason_not_counted_zero(env, capsys):
    env.build_done("b1")
    lines = env.ledger_bytes().split(b"\n")
    (env.state / "ledger.jsonl").write_bytes(b"\n".join(lines[1:]))
    _, out = run_table(capsys, dump(env.records, make_record("ok1")), env.state)
    assert "LEDGER_UNREADABLE" in out
    assert "counted 0" not in out


def test_unreadable_ledger_prints_reason_not_zero(env, capsys):
    with (env.state / "ledger.jsonl").open("ab") as handle:
        handle.write(b"{garbage\n")
    _, out = run_table(capsys, dump(env.records, make_record("ok1")), env.state)
    assert "LEDGER_UNREADABLE" in out
    assert "counted 0" not in out
    assert "build repair" not in out  # not a torn tail, so no repair hint


def test_torn_ledger_prints_unreadable_and_repair_hint(env, capsys):
    with (env.state / "ledger.jsonl").open("ab") as handle:
        handle.write(b'{"type": "settle"')
    before = env.ledger_bytes()
    _, out = run_table(capsys, dump(env.records, make_record("ok1")), env.state)
    assert "LEDGER_UNREADABLE" in out
    assert "build repair" in out
    assert env.ledger_bytes() == before  # the table repairs nothing


def test_missing_aborts_file_prints_reason_not_zero(env, capsys):
    (env.state / "aborts.jsonl").unlink()
    _, out = run_table(capsys, dump(env.records, make_record("ok1")), env.state)
    assert "ABORTS_NOT_FOUND" in out
    assert "aborts: 0" not in out


def test_unreadable_aborts_file_prints_reason_not_zero(env, capsys):
    (env.state / "aborts.jsonl").write_text("{not json\n", encoding="utf-8")
    _, out = run_table(capsys, dump(env.records, make_record("ok1")), env.state)
    assert "ABORTS_UNREADABLE" in out
    assert "aborts: 0" not in out


def test_no_approval_prints_reason(tmp_path, monkeypatch, capsys):
    env = make_env(tmp_path, monkeypatch, approved=False)
    _, out = run_table(capsys, dump(env.records, make_record("ok1")), env.state)
    assert "NO_APPROVAL" in out
    assert "counted 0" not in out


def test_footer_names_unmeasured_builds_and_says_counted(env, capsys):
    env.clock.at(10, 0)
    assert env.start(build_id="b1")[0] == 0
    env.spend_bad_line(10, 5)
    env.clock.at(10, 30)
    assert env.end("b1")[0] == 0
    assert env.finish("b1", "--not-accepted")[0] == 0
    assert env.settles("b1")[-1]["basis"] == "unmeasured"
    _, out = run_table(capsys, dump(env.records, make_record("ok1")), env.state)
    assert "actual unknown for 1 builds: b1" in out
    assert "ledger: counted 1.000000 USD of 10.000000 USD" in out
    assert "not a bill (not 'spent')" in out
    assert "per-build cap 1.000000 USD" in out


def test_footer_names_zero_unknown_builds_when_all_measured(env, capsys):
    env.build_done("b1")
    _, out = run_table(capsys, dump(env.records, make_record("ok1")), env.state)
    assert "actual unknown for 0 builds: 0" in out


def test_footer_names_open_ended_last_build(env, capsys):
    env.build_done("b1")
    _, out = run_table(capsys, dump(env.records, make_record("ok1")), env.state)
    assert (
        "windows close at the next build start; last build b1 open-ended since its end "
        "unless remeasured"
    ) in out


def test_footer_shows_effective_ceiling_and_amend_count(env, capsys):
    code, said = env.amend("--ceiling-usd", "25", typed=("25",))
    assert code == 0, said
    _, out = run_table(capsys, dump(env.records, make_record("ok1")), env.state)
    assert "counted 0.000000 USD of 25.000000 USD, amended 1 times" in out


def test_table_refuses_when_state_dir_unresolvable_but_still_prints_records(
    env, capsys, monkeypatch, tmp_path
):
    folder = dump(env.records, make_record("ok1"))
    monkeypatch.delenv(build.STATE_ENV)
    code, out = run_table(capsys, folder, None)
    assert code != 0
    assert "ok1 |" in out
    assert "STATE_UNRESOLVABLE" in out
    assert build.STATE_ENV in out
    assert str(tmp_path) not in out
    assert "counted" not in out.replace("'counted'", "")
    inside = build.checkout_root() / "tools" / "benchmark" / "tests"
    code, out = run_table(capsys, folder, inside)
    assert code != 0
    assert "STATE_UNRESOLVABLE" in out
    assert "ok1 |" in out


def run_eval_record() -> dict:
    path = Path(__file__).parent / "fixtures" / "record_v4_run_eval.json"
    return json.loads(path.read_text(encoding="utf-8"))


def test_run_eval_record_never_raises_a_groups_n(tmp_path, env, capsys) -> None:
    builds = [make_record("b1"), make_record("b2", schema="benchmark-record/4", kind="build")]
    _, before = run_table(capsys, dump(tmp_path / "r1", *builds), env.state)
    _, after = run_table(capsys, dump(tmp_path / "r2", *builds, run_eval_record()), env.state)
    assert "-- task t1, arm pipeline, n = 2" in before
    skipped = "run_eval records: 1 (not builds, not in this table)\n"
    assert after.replace(skipped, "") == before and skipped in after
    assert table.render_records([*builds, run_eval_record()]) == table.render_records(builds)


def test_only_run_eval_records_is_zero_builds_not_a_bare_header(tmp_path, env, capsys) -> None:
    code, out = run_table(capsys, dump(tmp_path / "r", run_eval_record()), env.state)
    assert code == 1
    assert "0 build records in r" in out and "run_eval records: 1" in out
    assert table.HEADER not in out


def test_recovered_ledger_says_so_in_the_footer(env, capsys):
    (env.state / "ledger.jsonl").write_bytes(b"#\n")
    _, out = run_table(capsys, dump(env.records, make_record("ok1")), env.state)
    assert "build recover" in out and "build repair" not in out
    assert env.run("recover", stdin=Tty("stopped", "10"))[0] == 0
    _, out = run_table(capsys, env.records, env.state)
    assert "recovered: 10" in out or "recovered: $10" in out
    assert "not measured" in out


# ---- schema /5 readers (hand-built dicts: the writer does not emit /5 yet) ---------------------


def _v5(build_id: str, **over: Any) -> dict:
    record = make_record(build_id)
    record["schema"] = "benchmark-record/5"
    record["harness_source"] = {"commit": "a" * 40, "dirty": False, "dirty_paths": []}
    record.update(over)
    return record


def _untrusted(build_id: str = "u1") -> dict:
    return _v5(build_id, accepted=False, accepted_by="untrusted", score_trust="untrusted-source")


def test_untrusted_cell_and_n_line(capsys):
    lines = table.render_records([make_record("ok1"), _untrusted("u1")])
    row = next(x for x in lines if x.startswith("u1 |"))
    assert row.split(" | ")[2].strip() == "not accepted (untrusted source: dirty tree)"
    assert (
        "-- task t1, arm pipeline, n = 1, accepted = 1, unmeasured = 0" in lines
    )  # untrusted: FA-006
    assert not build.is_accepted(_untrusted())


def test_source_not_recorded_suffix_only_before_v5():
    lines = table.render_records([make_record("old1"), _v5("new1")])
    old = next(x for x in lines if x.startswith("old1 |")).split(" | ")[2].strip()
    new = next(x for x in lines if x.startswith("new1 |")).split(" | ")[2].strip()
    assert old == "accepted (source not recorded)"
    assert new == "accepted"


def zero_session_accepted_record(build_id: str = "z1") -> dict:
    """Acceptance says passed, but the window measured nothing: every metric is a reason."""
    names = list(GOOD_METRICS)
    return make_record(
        build_id,
        metrics={},
        not_applicable=dict.fromkeys(names, reasons.NO_MATCHING_RECORDS),
    )


def test_zero_session_record_renders_unmeasured_and_is_never_accepted(env, capsys):
    folder = dump(env.records, zero_session_accepted_record("z1"), make_record("ok1"))
    assert zero_session_accepted_record("z1")["accepted"] is True
    _, out = run_table(capsys, folder, env.state)
    cell = _line(out, "z1 |").split(" | ")[2].strip()
    assert cell == f"unmeasured ({reasons.NO_MATCHING_RECORDS})"
    assert "accepted" not in cell
    header = _line(out, "-- task t1, arm pipeline")
    assert "n = 2, accepted = 1, unmeasured = 1" in header


def test_break_it_a_measured_accepted_record_still_counts(env, capsys):
    folder = dump(env.records, make_record("ok1"), make_record("ok2"))
    _, out = run_table(capsys, folder, env.state)
    assert "accepted = 2, unmeasured = 0" in out
