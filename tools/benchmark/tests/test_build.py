"""Step 1 of the ledger plan: state directory, start, end, finish, abort. No model calls."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from tools.benchmark import build, harness, reasons
from tools.benchmark.record import ARMS, validate_record
from tools.benchmark.tests.build_helpers import (
    CAP,
    CLEAN_SOURCE,
    OTHER_MODEL,
    Tty,
    accepted_scorer,
    make_env,
)

REPO_ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture
def env(tmp_path, monkeypatch):
    return make_env(tmp_path, monkeypatch)


# ---- the state directory ----------------------------------------------------------------


def _run_start(tmp_path, monkeypatch, setup):
    """Run `start` with the state variable arranged by `setup`; return (code, out)."""
    env = make_env(tmp_path, monkeypatch)
    setup(env)
    return env, env.start()


def _assert_refused_without_path(env, result, tmp_path):
    code, out = result
    assert code != 0
    assert build.STATE_ENV in out
    assert str(tmp_path) not in out
    assert not env.has_marker()


def test_state_dir_refuses_when_env_unset(tmp_path, monkeypatch):
    env, result = _run_start(tmp_path, monkeypatch, lambda e: monkeypatch.delenv(build.STATE_ENV))
    _assert_refused_without_path(env, result, tmp_path)


def test_state_dir_refuses_when_env_empty(tmp_path, monkeypatch):
    env, result = _run_start(
        tmp_path, monkeypatch, lambda e: monkeypatch.setenv(build.STATE_ENV, "")
    )
    _assert_refused_without_path(env, result, tmp_path)


def test_state_dir_refuses_when_env_missing(tmp_path, monkeypatch):
    missing = tmp_path / "nowhere"
    env, result = _run_start(
        tmp_path, monkeypatch, lambda e: monkeypatch.setenv(build.STATE_ENV, str(missing))
    )
    _assert_refused_without_path(env, result, tmp_path)
    assert not missing.exists()


def test_state_dir_refuses_when_env_not_a_directory(tmp_path, monkeypatch):
    afile = tmp_path / "afile"
    afile.write_text("x")
    env, result = _run_start(
        tmp_path, monkeypatch, lambda e: monkeypatch.setenv(build.STATE_ENV, str(afile))
    )
    _assert_refused_without_path(env, result, tmp_path)
    assert afile.read_text() == "x"


def test_state_dir_refuses_when_env_inside_the_checkout(tmp_path, monkeypatch):
    checkout = tmp_path / "checkout"
    inside = checkout / "sub"
    inside.mkdir(parents=True)
    monkeypatch.setattr(build, "checkout_root", lambda: checkout.resolve())
    env, result = _run_start(
        tmp_path, monkeypatch, lambda e: monkeypatch.setenv(build.STATE_ENV, str(inside))
    )
    _assert_refused_without_path(env, result, tmp_path)
    assert list(inside.iterdir()) == []


def test_state_dir_refuses_when_env_symlink_into_the_checkout(tmp_path, monkeypatch):
    checkout = tmp_path / "checkout"
    inside = checkout / "sub"
    inside.mkdir(parents=True)
    link = tmp_path / "link"
    link.symlink_to(inside)
    monkeypatch.setattr(build, "checkout_root", lambda: checkout.resolve())
    env, result = _run_start(
        tmp_path, monkeypatch, lambda e: monkeypatch.setenv(build.STATE_ENV, str(link))
    )
    _assert_refused_without_path(env, result, tmp_path)
    assert list(inside.iterdir()) == []


def test_state_dir_flag_goes_through_the_same_checks(tmp_path, monkeypatch):
    env = make_env(tmp_path, monkeypatch)
    inside = tmp_path / "checkout"
    inside.mkdir()
    monkeypatch.setattr(build, "checkout_root", lambda: inside.resolve())
    code, out = env.run("preflight", "--state-dir", str(inside))
    assert code != 0 and build.STATE_ENV in out and str(tmp_path) not in out


# ---- start, end, finish -----------------------------------------------------------------


def test_start_end_finish_writes_a_record_that_validates(env):
    env.build_through_end("b1", spend_micro=300_000)
    code, out = env.finish("b1", "--not-accepted")
    assert code == 0, out
    record = env.record("b1")
    validate_record(record)
    assert isinstance(record["metrics"]["cost_micro_usd"], int)
    assert record["metrics"]["cost_micro_usd"] == 300_000
    assert record["metrics"]["wall_seconds"] == 30 * 60
    assert record["accepted_by"] == "operator-flag"
    assert not env.has_marker()


def test_finish_with_no_marker_fails(env):
    code, _out = env.finish("b1", "--not-accepted")
    assert code != 0
    assert not (env.records / "b1.json").exists()


def test_finish_before_end_fails_and_keeps_the_marker(env):
    env.clock.at(10, 0)
    assert env.start(build_id="b1")[0] == 0
    before = env.marker_bytes()
    code, out = env.finish("b1", "--not-accepted")
    assert code != 0 and "build end b1" in out
    assert env.marker_bytes() == before
    assert not (env.records / "b1.json").exists()


def test_second_start_with_a_marker_fails_and_leaves_the_marker_identical(env):
    env.clock.at(10, 0)
    assert env.start(build_id="b1")[0] == 0
    marker, ledger = env.marker_bytes(), env.ledger_bytes()
    code, _ = env.start(build_id="b2")
    assert code != 0
    assert env.marker_bytes() == marker
    assert env.ledger_bytes() == ledger


def test_start_with_live_marker_names_end_finish_and_abort(env):
    env.clock.at(10, 0)
    env.start(build_id="b1")
    code, out = env.start(build_id="b2")
    assert code != 0
    assert "build end b1" in out and "build finish b1" in out and "build abort b1" in out
    assert str(env.state) not in out


def test_abort_removes_the_marker_writes_no_record_and_appends_to_aborts(env):
    env.clock.at(10, 0)
    env.start(build_id="b1")
    code, out = env.abort("b1", "changed my mind")
    assert code == 0, out
    assert not env.has_marker()
    assert not (env.records / "b1.json").exists()
    lines = (env.state / "aborts.jsonl").read_text().splitlines()
    assert [json.loads(x) for x in lines] == [{"id": "b1", "reason": "changed my mind"}]


def test_abort_refuses_a_reason_holding_a_home_path(env):
    env.clock.at(10, 0)
    env.start(build_id="b1")
    code, _ = env.abort("b1", "see /Users/someone/notes")
    assert code != 0
    assert env.has_marker()


def test_finish_with_an_unpriced_model_records_unpriced_model_and_deletes_the_marker(env):
    env.clock.at(10, 0)
    env.start(build_id="b1")
    env.spend(
        10,
        5,
        100_000,
        model=OTHER_MODEL,
        usage={
            "input_tokens": 10,
            "output_tokens": 10,
            "cache_creation_input_tokens": 0,
            "cache_read_input_tokens": 0,
        },
    )
    env.clock.at(10, 30)
    env.end("b1")
    code, _ = env.finish("b1", "--not-accepted")
    assert code == 0
    record = env.record("b1")
    validate_record(record)
    assert record["not_applicable"]["cost_micro_usd"] == reasons.UNPRICED_MODEL
    assert record["unpriced_models"] == [OTHER_MODEL]
    assert not env.has_marker()


def test_finish_with_a_malformed_line_gives_lines_skipped_in_every_metric(env):
    env.clock.at(10, 0)
    env.start(build_id="b1")
    env.spend_bad_line(10, 5)
    env.clock.at(10, 30)
    env.end("b1")
    assert env.finish("b1", "--not-accepted")[0] == 0
    record = env.record("b1")
    validate_record(record)
    for name in ("calls", "input_tokens", "output_tokens", "cost_micro_usd"):
        assert record["not_applicable"][name] == reasons.LINES_SKIPPED, name


def test_finish_with_a_record_lacking_cwd_gives_cwd_missing(env):
    from tools.benchmark.tests.helpers import assistant, write_jsonl

    env.clock.at(10, 0)
    env.start(build_id="b1")
    write_jsonl(env.projects / "nocwd.jsonl", [assistant("m9", minute=6, cwd=None, model="x")])
    env.spend(10, 5, 100_000)
    env.clock.at(10, 30)
    env.end("b1")
    assert env.finish("b1", "--not-accepted")[0] == 0
    record = env.record("b1")
    assert record["not_applicable"]["cost_micro_usd"] == reasons.CWD_MISSING


def _scored_finish(env, scorer, build_id="b1"):
    env.build_through_end(build_id)
    return env.finish(
        build_id, "--build-dir", str(env.repo), "--telemetry-dir", str(env.projects), scorer=scorer
    )


def test_canary_tripped_finishes_not_accepted_with_the_fixed_leak_response(env):
    def scorer(*_a, **_k):
        return harness.Acceptance(True, 5, "tripped", (), 1, None)

    code, out = _scored_finish(env, scorer)
    assert code == 0, out
    record = env.record("b1")
    validate_record(record)
    assert record["accepted"] is False
    assert record["acceptance"]["leak_response"] == "canary tripped; build not accepted"


def test_canary_not_run_finishes_with_a_record_not_accepted(env):
    def scorer(*_a, **_k):
        return harness.Acceptance(True, 5, "not_run", (), 1, None)

    code, _ = _scored_finish(env, scorer)
    assert code == 0
    record = env.record("b1")
    validate_record(record)
    assert record["accepted"] is False


def test_a_clean_canary_with_a_pass_is_accepted_by_harness(env):
    code, _ = _scored_finish(env, accepted_scorer)
    assert code == 0
    record = env.record("b1")
    assert record["accepted"] is True and record["accepted_by"] == "harness"
    assert build.is_accepted(record)


def test_missing_projects_dir_at_finish_refuses_with_no_record_and_the_marker_intact(env):
    env.build_through_end("b1")
    marker = env.marker_bytes()
    shutil.rmtree(env.projects)
    code, _out = env.finish("b1", "--not-accepted")
    assert code != 0
    assert not (env.records / "b1.json").exists()
    assert env.marker_bytes() == marker


def test_missing_projects_dir_at_start_refuses_and_preflight_lists_it(env):
    shutil.rmtree(env.projects)
    code, out = env.start(build_id="b1")
    assert code != 0
    assert "--projects-dir" in out and "build abort <id>" in out
    assert str(env.projects) not in out
    env2_code, out2 = env.run("preflight", "--projects-dir", str(env.projects))
    assert env2_code != 0 and "projects directory cannot be read" in out2


def test_finish_refuses_a_missing_projects_dir_and_names_abort(env):
    env.build_through_end("b1")
    shutil.rmtree(env.projects)
    code, out = env.finish("b1", "--not-accepted")
    assert code != 0 and "build abort <id>" in out and str(env.projects) not in out


@pytest.mark.parametrize("bad", ["a/b", "A1", "b1-r2", "..", ".hidden"])
def test_start_refuses_bad_ids_with_no_marker(env, bad):
    code, _ = env.start(build_id=bad)
    assert code != 0
    assert not env.has_marker()
    assert len(env.lines()) == 1  # header only


def test_start_refuses_upper_case_id(env):
    code, out = env.start(build_id="Build1")
    assert code != 0 and "lower case" in out
    assert not env.has_marker()


def test_start_refuses_reserved_r_suffix_id(env):
    code, out = env.start(build_id="build1-r2")
    assert code != 0 and "-r<digits>" in out
    assert not env.has_marker()


def test_start_refuses_an_arm_outside_arms(env):
    code, _ = env.start(arm="freestyle", build_id="b1")
    assert code != 0 and not env.has_marker()
    assert "pipeline" in ARMS


def test_guard_not_armed_gives_accepted_by_harness(env):
    def scorer(*_a, **_k):
        return harness.Acceptance(False, 0, None, None, None, reasons.GUARD_NOT_ARMED)

    code, _ = _scored_finish(env, scorer)
    assert code == 0
    record = env.record("b1")
    validate_record(record)
    assert record["accepted_by"] == "harness" and record["accepted"] is False


def test_guard_not_armed_record_is_never_counted_accepted(env):
    def scorer(*_a, **_k):
        return harness.Acceptance(False, 0, None, None, None, reasons.GUARD_NOT_ARMED)

    _scored_finish(env, scorer)
    assert build.is_accepted(env.record("b1")) is False
    assert build.is_accepted({"accepted": False, "accepted_by": "operator-flag"}) is False
    assert build.is_accepted({"accepted": False, "accepted_by": "none"}) is False
    assert build.is_accepted({"accepted": True, "accepted_by": "operator-flag"}) is False
    assert build.is_accepted({"accepted": True, "accepted_by": "none"}) is False
    assert build.is_accepted({"accepted": True, "accepted_by": "harness"}) is True


def test_finish_resumes_when_record_exists_with_marker(env):
    env.build_through_end("b1", spend_micro=300_000)
    assert env.finish("b1", "--not-accepted")[0] == 0
    # Rebuild the crash shape: record written, settle and marker not yet.
    record_bytes = (env.records / "b1.json").read_bytes()
    marker = json.dumps(
        {
            "id": "b1",
            "task": "t1",
            "arm": "pipeline",
            "started_at": "2026-12-10T10:00:00+00:00",
            "ended_at": "2026-12-10T10:30:00+00:00",
            "cwd": env.cwd,
            "projects_dir": str(env.projects),
        }
    )
    (env.state / "marker.json").write_text(marker)
    code, out = env.finish("b1", "--not-accepted")
    assert code == 0, out
    assert (env.records / "b1.json").read_bytes() == record_bytes
    assert not env.has_marker()
    assert (env.state / "aborts.jsonl").read_text() == ""
    assert len(env.settles("b1")) == 1  # already settled: no second line


def test_finish_refuses_existing_record_without_marker(env):
    env.build_done("b1")
    before = (env.records / "b1.json").read_bytes()
    code, _ = env.finish("b1", "--not-accepted")
    assert code != 0
    assert (env.records / "b1.json").read_bytes() == before


def test_finish_prints_pricing_limits_line(env):
    env.build_through_end("b1")
    code, out = env.finish("b1", "--not-accepted")
    assert code == 0
    for needle in ("long-prompt", "time-to-live", "batch", "tool fees"):
        assert needle in build.PRICING_LIMITS_LINE
    assert build.PRICING_LIMITS_LINE in out


def test_marker_is_written_by_atomic_replace(env, monkeypatch):
    real = os.replace
    targets: list[str] = []

    def spy(src, dst):
        targets.append(Path(dst).name)
        real(src, dst)

    monkeypatch.setattr(os, "replace", spy)
    env.clock.at(10, 0)
    env.start(build_id="b1")
    assert targets.count("marker.json") == 1
    env.clock.at(10, 30)
    env.end("b1")
    assert targets.count("marker.json") == 2


def test_unreadable_marker_refusal_names_abort(env):
    env.clock.at(10, 0)
    env.start(build_id="b1")
    (env.state / "marker.json").write_text("{not json")
    for argv in (("end", "b1"), ("finish", "b1", "--not-accepted")):
        code, out = env.run(*argv)
        assert code != 0 and "build abort <id>" in out
    code, out = env.start(build_id="b2")
    assert code != 0 and "build abort <id>" in out
    assert str(env.state) not in out


def test_missing_projects_dir_refusal_names_its_exit(env):  # start and finish
    env.build_through_end("b1")
    shutil.rmtree(env.projects)
    code, out = env.finish("b1", "--not-accepted")
    assert code != 0 and "build abort <id>" in out and "--projects-dir" in out
    code, out = env.start(build_id="b2")
    assert code != 0 and "build abort <id>" in out and "--projects-dir" in out


# ---- cwd rules --------------------------------------------------------------------------


def test_start_refuses_cwd_that_is_a_subdirectory(env):
    sub = env.repo / "sub"
    sub.mkdir()
    code, _ = env.start(build_id="b1", cwd=str(sub))
    assert code != 0 and not env.has_marker()


def test_start_refuses_cwd_that_does_not_exist(env):
    code, _ = env.start(build_id="b1", cwd=str(env.repo / "missing"))
    assert code != 0 and not env.has_marker()


def test_start_refuses_cwd_that_is_not_a_git_checkout(env, tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()
    code, _ = env.start(build_id="b1", cwd=str(plain))
    assert code != 0 and not env.has_marker()


def test_start_admits_cwd_that_is_the_git_top_level(env):
    code, out = env.start(build_id="b1")
    assert code == 0, out
    assert json.loads(env.marker_bytes())["cwd"] == env.cwd


# ---- a scorer that raises ---------------------------------------------------------------


def test_finish_with_a_raising_scorer_writes_record_settles_and_exits_nonzero(env):
    def scorer(*_a, **_k):
        raise RuntimeError("secret detail /Users/someone/path")

    code, out = _scored_finish(env, scorer)
    assert code != 0
    record = env.record("b1")
    validate_record(record)
    assert record["accepted_by"] == "none" and record["accepted"] is False
    assert record["not_applicable"]["human_turns_to_accept"] == reasons.ACCEPTANCE_NOT_RUN
    assert len(env.settles("b1")) == 1
    assert not env.has_marker()
    assert "RuntimeError" in out
    assert "secret detail" not in out and "/Users/" not in out


def test_finish_flags_conflict(env):
    env.build_through_end("b1")
    code, _ = env.finish("b1", "--not-accepted", "--build-dir", "x", "--telemetry-dir", "y")
    assert code != 0 and env.has_marker()
    code, _ = env.finish("b1", "--build-dir", "x")
    assert code != 0 and env.has_marker()


def test_end_twice_refuses(env):
    env.clock.at(10, 0)
    env.start(build_id="b1")
    assert env.end("b1")[0] == 0
    marker = env.marker_bytes()
    assert env.end("b1")[0] != 0
    assert env.marker_bytes() == marker


def test_records_directory_is_git_ignored():
    done = subprocess.run(
        ["git", "-C", str(REPO_ROOT), "check-ignore", "tools/benchmark/records/x.json"],
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0
    assert "tools/benchmark/records/x.json" in done.stdout


def test_the_cap_is_the_reserve_written_at_start(env):
    env.start(build_id="b1")
    reserve = next(x for x in env.lines() if x["type"] == "reserve")
    assert reserve["micro_usd"] == CAP and Tty("x").isatty()


# ---- the suite a build is scored against, and a build in a directory of its own ------------


def test_finish_scores_against_the_suite_named_by_the_marker_task(env):
    seen = {}

    def scorer(*args, **kw):
        seen.update(kw)
        return accepted_scorer()

    env.clock.at(10, 0)
    assert env.start(task="doc_task", build_id="b1")[0] == 0
    env.spend(10, 5, 300_000)
    env.clock.at(10, 30)
    assert env.end("b1")[0] == 0
    code, out = env.finish(
        "b1", "--build-dir", str(env.repo), "--telemetry-dir", str(env.projects), scorer=scorer
    )
    assert code == 0, out
    assert seen == {"suite": "doc_task"}


def _second_repo(env) -> str:
    other = env.repo.parent / "repo2"
    other.mkdir()
    subprocess.run(["git", "init", "-q", str(other)], check=True, capture_output=True)
    return str(other.resolve())


def test_start_in_another_directory_is_admitted_after_a_build_elsewhere(env):
    env.build_done("b1")
    env.clock.at(11, 0)
    code, out = env.start(build_id="b2", cwd=_second_repo(env))
    assert code == 0, out
    assert json.loads(env.marker_bytes())["id"] == "b2"


def test_start_elsewhere_still_counts_late_spend_where_the_last_build_ran(env):
    env.build_done("b1", spend_micro=300_000)
    assert env.ledger().largest("b1") == CAP
    env.spend(10, 40, 900_000)  # after `end`, in the first build's directory
    env.clock.at(11, 0)
    code, out = env.start(build_id="b2", cwd=_second_repo(env))
    assert code == 0, out
    assert env.settles("b1")[-1]["micro_usd"] == 1_200_000


# ---- a second session in the build's window ------------------------------------------------


def _two_sessions_through_end(env):
    env.clock.at(10, 0)
    assert env.start(build_id="b1")[0] == 0
    env.spend(10, 5, 300_000)
    env.spend(10, 10, 200_000)  # another session in the same directory and window
    env.clock.at(10, 30)
    assert env.end("b1")[0] == 0


def test_finish_refuses_a_window_holding_a_second_session_and_keeps_the_marker(env):
    _two_sessions_through_end(env)
    before = env.ledger_bytes()
    code, out = env.finish("b1", "--not-accepted")
    assert code != 0
    assert "2 session" in out and "--sessions 2" in out and "build abort b1" in out
    assert env.has_marker() and env.ledger_bytes() == before
    assert not (env.records / "b1.json").exists()


def test_finish_admits_the_session_count_the_operator_states(env):
    _two_sessions_through_end(env)
    code, out = env.finish("b1", "--not-accepted", "--sessions", "2")
    assert code == 0, out
    assert env.record("b1")["window"]["sessions"] == 2


def test_finish_treats_matched_records_without_a_session_id_as_unmeasured(env):
    env.clock.at(10, 0)
    assert env.start(build_id="b1")[0] == 0
    path = env.spend(10, 5, 300_000)
    lines = [json.loads(x) for x in path.read_text().splitlines()]
    for rec in lines:
        rec.pop("sessionId", None)
    path.write_text("".join(json.dumps(r) + "\n" for r in lines), encoding="utf-8")
    env.clock.at(10, 30)
    assert env.end("b1")[0] == 0
    code, out = env.finish("b1", "--not-accepted")
    assert code == 0, out
    record = env.record("b1")
    assert record["not_applicable"]["cost_micro_usd"] == reasons.NO_MATCHING_RECORDS
    settle = env.settles("b1")[-1]
    assert settle["basis"] == "unmeasured" and settle["micro_usd"] == CAP


# ---- schema /5: the harness source at start and finish -----------------------------------------


def _dirty(paths=("tools/benchmark/harness.py",)):
    return {"commit": "c" * 40, "dirty": True, "dirty_paths": list(paths)}


def test_start_refuses_on_a_dirty_harness_source_before_the_reserve(env, monkeypatch):
    monkeypatch.setattr(build, "checkout_source", lambda *a, **k: _dirty())
    before = env.ledger_bytes()
    code, out = env.start(build_id="b1")
    assert code != 0 and "tools/benchmark/harness.py" in out
    assert not env.has_marker() and env.ledger_bytes() == before


def test_start_refuses_on_an_unreadable_harness_source(env, monkeypatch):
    monkeypatch.setattr(
        build,
        "checkout_source",
        lambda *a, **k: {"commit": "unknown", "dirty": True, "dirty_paths": ["<git unreadable>"]},
    )
    code, _out = env.start(build_id="b1")
    assert code != 0 and not env.has_marker()


def test_finish_on_a_dirty_checkout_writes_untrusted_and_is_not_accepted(env, monkeypatch):
    env.build_through_end("b1")
    monkeypatch.setattr(build, "checkout_source", lambda *a, **k: _dirty())
    code, out = env.finish(
        "b1",
        "--build-dir",
        str(env.repo),
        "--telemetry-dir",
        str(env.projects),
        scorer=accepted_scorer,
    )
    assert code == 0, out
    record = env.record("b1")
    validate_record(record)
    assert record["accepted_by"] == "untrusted" and record["accepted"] is False
    assert not build.is_accepted(record)


def test_finish_where_the_tree_is_dirtied_during_scoring_is_untrusted(env, monkeypatch):
    env.build_through_end("b1")
    state = {"dirty": False}
    monkeypatch.setattr(
        build,
        "checkout_source",
        lambda *a, **k: _dirty() if state["dirty"] else dict(CLEAN_SOURCE),
    )

    def scorer(*a, **k):
        state["dirty"] = True  # the fake scorer edits an in-scope file
        return accepted_scorer(*a, **k)

    code, out = env.finish(
        "b1", "--build-dir", str(env.repo), "--telemetry-dir", str(env.projects), scorer=scorer
    )
    assert code == 0, out
    record = env.record("b1")
    assert record["accepted_by"] == "untrusted" and record["accepted"] is False
    assert record["harness_source"]["dirty_paths"] == ["tools/benchmark/harness.py"]


def test_finish_where_head_moves_during_scoring_is_untrusted_with_head_sentinel(env, monkeypatch):
    env.build_through_end("b1")
    state = {"moved": False}
    clean_b = {"commit": "b" * 40, "dirty": False, "dirty_paths": []}
    monkeypatch.setattr(
        build,
        "checkout_source",
        lambda *a, **k: clean_b if state["moved"] else dict(CLEAN_SOURCE),
    )

    def scorer(*a, **k):
        state["moved"] = True
        return accepted_scorer(*a, **k)

    code, out = env.finish(
        "b1", "--build-dir", str(env.repo), "--telemetry-dir", str(env.projects), scorer=scorer
    )
    assert code == 0, out
    record = env.record("b1")
    assert record["harness_source"]["dirty_paths"] == ["HEAD"]
    assert record["accepted_by"] == "untrusted"
