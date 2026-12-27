"""Step 2 of the ledger plan: approve, reserve, settle, admission, lock, preflight."""

from __future__ import annotations

import fcntl
import json
import os
import shutil
import stat
import threading

import pytest

from prototyper import prices
from tools.benchmark import build, harness, reasons
from tools.benchmark.tests.build_helpers import (
    CAP,
    OTHER_MODEL,
    Tty,
    make_env,
)
from tools.benchmark.tests.helpers import assistant, write_jsonl


@pytest.fixture
def env(tmp_path, monkeypatch):
    return make_env(tmp_path, monkeypatch)


def _snapshot(env):
    return {p.name: p.read_bytes() for p in env.state.iterdir() if p.is_file()}


# ---- start refusals ---------------------------------------------------------------------


def test_start_refuses_without_approval(tmp_path, monkeypatch):
    env = make_env(tmp_path, monkeypatch, approved=False)
    code, out = env.start(build_id="b1")
    assert code != 0 and "approve" in out
    assert not (env.state / "ledger.jsonl").exists() and not env.has_marker()


def _damage_then_start(env, mutate):
    mutate(env.state / "ledger.jsonl")
    before = _snapshot(env)
    code, out = env.start(build_id="b1")
    assert code != 0
    assert "ask Ramsey" in out
    assert _snapshot(env) == before
    assert not env.has_marker()


def test_start_refuses_absent_ledger(env):
    _damage_then_start(env, lambda p: p.unlink())


def test_start_refuses_unparseable_ledger(env):
    _damage_then_start(env, lambda p: p.write_bytes(b"not json at all\n"))


def test_start_refuses_zero_byte_ledger(env):
    _damage_then_start(env, lambda p: p.write_bytes(b""))


def test_start_refuses_header_not_matching_approval(env):
    def mutate(path):
        head = json.loads(path.read_text())
        head["ceiling_micro_usd"] += 1
        path.write_text(json.dumps(head) + "\n")

    _damage_then_start(env, mutate)


def test_start_refuses_unpriced_estimate(env):
    env.write_estimate("est1", status="unpriced")
    code, out = env.start(build_id="b1")
    assert code != 0 and "est1" in out and "unpriced" in out
    assert not env.has_marker()


def test_start_refuses_changed_price_date(env, monkeypatch):
    monkeypatch.setattr(prices, "SOURCE_DATE", "2099-01-01")
    code, out = env.start(build_id="b1")
    assert code != 0 and "price table date changed" in out
    assert not env.has_marker()


def test_start_refuses_missing_projects_dir(env):
    shutil.rmtree(env.projects)
    code, out = env.start(build_id="b1")
    assert code != 0 and "projects directory" in out
    assert not env.has_marker()


def test_start_refuses_unreadable_hidden_dir(env, monkeypatch, tmp_path):
    monkeypatch.setenv(harness.HIDDEN_ENV, str(tmp_path / "nope"))
    code, out = env.start(build_id="b1")
    assert code != 0 and "hidden test directory" in out
    assert not env.has_marker()


def test_start_unreadable_hidden_dir_names_the_variable_and_no_path(env, monkeypatch, tmp_path):
    monkeypatch.setenv(harness.HIDDEN_ENV, str(tmp_path / "nope"))
    _code, out = env.start(build_id="b1")
    assert harness.HIDDEN_ENV in out
    assert str(tmp_path) not in out


@pytest.mark.parametrize(
    "command", ["start", "finish", "abort", "remeasure", "acknowledge", "approve"]
)
def test_every_spend_command_refuses_a_damaged_ledger_and_says_ask_ramsey(env, command):
    (env.state / "ledger.jsonl").write_bytes(b"{broken\n")
    before = _snapshot(env)
    if command == "start":
        code, out = env.start(build_id="b1")
    elif command == "finish":
        code, out = env.finish("b1", "--not-accepted")
    elif command == "abort":
        code, out = env.abort("b1")
    elif command == "remeasure":
        code, out = env.remeasure("b1")
    elif command == "acknowledge":
        code, out = env.acknowledge("b1", "1")
    else:
        code, out = env.approve()
    assert code != 0
    assert "ask Ramsey" in out
    assert _snapshot(env) == before


def test_start_refuses_when_precondition_fails_before_any_reread_settle(env, monkeypatch):
    env.build_done("b1", spend_micro=300_000)
    env.spend(10, 45, 2_000_000)  # spend after b1's end: a re-read would append a settle
    env.clock.at(11, 0)
    monkeypatch.setattr(prices, "SOURCE_DATE", "2099-01-01")
    before = env.ledger_bytes()
    code, out = env.start(build_id="b2")
    assert code != 0 and "price table date changed" in out
    assert env.ledger_bytes() == before


def test_start_refuses_reserve_with_no_marker_and_no_settle_and_names_abort(env):
    env.clock.at(10, 0)
    env.start(build_id="b1")
    (env.state / "marker.json").unlink()
    before = env.ledger_bytes()
    code, out = env.start(build_id="b2")
    assert code != 0 and "build abort b1" in out
    assert env.ledger_bytes() == before


# ---- admission --------------------------------------------------------------------------


def test_start_admits_when_cap_fits(env):
    code, out = env.start(build_id="b1")
    assert code == 0, out
    reserve = next(x for x in env.lines() if x["type"] == "reserve")
    assert reserve["micro_usd"] == CAP and reserve["id"] == "b1"
    assert reserve["cwd"] == env.cwd and reserve["projects_dir"] == str(env.projects.resolve())


def test_start_admits_when_cap_equals_the_remaining_ceiling_exactly(tmp_path, monkeypatch):
    env = make_env(tmp_path, monkeypatch, approved=False)
    assert env.approve(ceiling="2", cap="1")[0] == 0
    env.build_done("b1", spend_micro=1_000_000)  # settles at 1 USD: remaining is exactly the cap
    env.clock.at(11, 0)
    code, out = env.start(build_id="b2")
    assert code == 0, out
    assert env.has_marker()


def test_start_refuses_when_cap_exceeds_remaining_ceiling(tmp_path, monkeypatch):
    env = make_env(tmp_path, monkeypatch, approved=False)
    assert env.approve(ceiling="2", cap="1")[0] == 0
    env.build_done("b1")  # settles at the reserve, 1 USD
    env.clock.at(11, 0)
    assert env.start(build_id="b2")[0] == 0
    env.spend(11, 5, 300_000)
    env.clock.at(11, 30)
    env.end("b2")
    assert env.finish("b2", "--not-accepted")[0] == 0
    env.clock.at(12, 0)
    code, out = env.start(build_id="b3")
    assert code != 0 and "ceiling exhausted" in out
    assert not env.has_marker()


def test_start_refuses_exhausted_ceiling_and_names_amend(tmp_path, monkeypatch):
    env = make_env(tmp_path, monkeypatch, approved=False)
    assert env.approve(ceiling="1", cap="1")[0] == 0
    env.build_done("b1")
    env.clock.at(11, 0)
    before = env.ledger_bytes()
    code, out = env.start(build_id="b2")
    assert code != 0
    for needle in ("counted", "ceiling", "remaining", "per-build cap", "build amend --ceiling-usd"):
        assert needle in out, needle
    assert env.ledger_bytes() == before


def test_aborted_build_reserve_counts_against_next_start(tmp_path, monkeypatch):
    env = make_env(tmp_path, monkeypatch, approved=False)
    assert env.approve(ceiling="2", cap="1")[0] == 0
    for n, build_id in enumerate(("b1", "b2")):
        env.clock.at(10 + n, 0)
        assert env.start(build_id=build_id)[0] == 0
        env.spend(10 + n, 5, 300_000)
        env.clock.at(10 + n, 30)
        assert env.abort(build_id)[0] == 0
    env.clock.at(13, 0)
    code, out = env.start(build_id="b3")
    assert code != 0 and "ceiling exhausted" in out


def test_start_refuses_changed_price_date_and_names_amend_restamp(env, monkeypatch):
    monkeypatch.setattr(prices, "SOURCE_DATE", "2099-01-01")
    code, out = env.start(build_id="b1")
    assert code != 0 and "build amend --restamp-price-date" in out
    assert "every ledger line is kept" in out


def test_start_refuses_missing_estimate_file_and_names_amend_estimate_id(env):
    (env.state / "estimates" / "est1.json").unlink()
    code, out = env.start(build_id="b1")
    assert code != 0 and "build amend --estimate-id" in out and "price_slice" in out


# ---- ids --------------------------------------------------------------------------------


def test_start_refuses_id_already_in_ledger(env):
    env.build_done("b1")
    env.clock.at(11, 0)
    code, out = env.start(build_id="b1")
    assert code != 0 and "already in the ledger" in out


def test_start_refuses_id_already_in_records_dir(env):
    env.records.mkdir()
    (env.records / "taken.json").write_text("{}")
    code, out = env.start(build_id="taken")
    assert code != 0 and "record" in out and not env.has_marker()


def test_start_refuses_id_differing_only_in_case(env):
    env.records.mkdir()
    (env.records / "Taken.json").write_text("{}")
    code, _out = env.start(build_id="taken")
    assert code != 0 and not env.has_marker()


def test_start_admits_when_v3_record_is_a_remeasure_of_a_reserved_id(env):
    env.build_done("b1")
    shutil.copy(env.records / "b1.json", env.records / "b1-r1.json")
    env.clock.at(11, 0)
    code, out = env.start(build_id="b2")
    assert code == 0, out


def test_start_refuses_v3_record_whose_base_id_has_no_reserve(env):
    env.build_done("b1")
    shutil.copy(env.records / "b1.json", env.records / "stray.json")
    env.clock.at(11, 0)
    code, out = env.start(build_id="b2")
    assert code != 0 and "no reserve" in out and not env.has_marker()


def test_start_refuses_v5_record_whose_base_id_has_no_reserve(env):
    env.build_done("b1")
    record = json.loads((env.records / "b1.json").read_text(encoding="utf-8"))
    record["schema"] = "benchmark-record/5"
    (env.records / "stray.json").write_text(json.dumps(record), encoding="utf-8")
    env.clock.at(11, 0)
    code, out = env.start(build_id="b2")
    assert code != 0 and "no reserve" in out and not env.has_marker()


# ---- settle -----------------------------------------------------------------------------


def _finish_after(env, writer, build_id="b1"):
    env.clock.at(10, 0)
    assert env.start(build_id=build_id)[0] == 0
    writer()
    env.clock.at(10, 30)
    env.end(build_id)
    return env.finish(build_id, "--not-accepted")


def test_finish_with_unpriced_model_settles_unmeasured_at_least_reserve(env):
    usage = {
        "input_tokens": 10,
        "output_tokens": 10,
        "cache_creation_input_tokens": 0,
        "cache_read_input_tokens": 0,
    }
    code, _out = _finish_after(
        env, lambda: env.spend(10, 5, 100_000, model=OTHER_MODEL, usage=usage)
    )
    assert code == 0
    (settle,) = env.settles("b1")
    assert settle["basis"] == "unmeasured" and settle["micro_usd"] >= CAP
    assert settle["reason"] == reasons.UNPRICED_MODEL
    assert settle["measured_micro_usd"] is None


def _bad_usage(env):
    write_jsonl(
        env.projects / "bad.jsonl", [assistant("mx", minute=6, cwd=env.cwd, usage=None, model="x")]
    )


def _no_cwd(env):
    write_jsonl(env.projects / "nocwd.jsonl", [assistant("mx", minute=6, cwd=None, model="x")])
    env.spend(10, 5, 100_000)


def _unreadable(env):
    path = env.spend(10, 5, 100_000)
    path.chmod(0)


@pytest.mark.parametrize(
    "reason",
    [
        reasons.LINES_SKIPPED,
        reasons.NO_MATCHING_RECORDS,
        reasons.CWD_MISSING,
        reasons.FILE_UNREADABLE,
        reasons.USAGE_FIELDS_MISSING,
    ],
)
def test_finish_with_reader_reason_settles_unmeasured_at_reserve(env, reason):
    def writer():
        if reason == reasons.LINES_SKIPPED:
            env.spend_bad_line(10, 5)
        elif reason == reasons.CWD_MISSING:
            _no_cwd(env)
        elif reason == reasons.FILE_UNREADABLE:
            _unreadable(env)
        elif reason == reasons.USAGE_FIELDS_MISSING:
            env.spend(10, 5, 100_000)
            _bad_usage(env)

    if reason == reasons.FILE_UNREADABLE:
        probe = env.projects / "probe"
        probe.write_text("x")
        probe.chmod(0)
        readable = os.access(probe, os.R_OK)
        probe.unlink()
        if readable:
            pytest.skip("running as a user that ignores file modes")
    code, out = _finish_after(env, writer)
    assert code == 0, out
    (settle,) = env.settles("b1")
    assert settle["micro_usd"] == CAP and settle["measured_micro_usd"] is None
    assert settle["basis"] == "unmeasured" and settle["reason"] == reason
    assert "actual unknown" in out
    for path in env.projects.glob("*.jsonl"):
        path.chmod(0o600)


def test_finish_partly_priced_is_unmeasured_with_lower_bound(env):
    usage = {
        "input_tokens": 10,
        "output_tokens": 10,
        "cache_creation_input_tokens": 0,
        "cache_read_input_tokens": 0,
    }

    def writer():
        env.spend(10, 5, 2_000_000, session="one")
        env.spend(10, 6, 100_000, model=OTHER_MODEL, usage=usage, session="one")

    code, _out = _finish_after(env, writer)
    assert code == 0
    (settle,) = env.settles("b1")
    assert settle["basis"] == "unmeasured"
    assert settle["measured_micro_usd"] == 2_000_000 and settle["micro_usd"] == 2_000_000
    assert settle["reason"] == reasons.UNPRICED_MODEL


def _crash_after_record(env, build_id, marker_bytes):
    """The shape a crash between the record write and the settle leaves."""
    lines = env.ledger_bytes().splitlines(keepends=True)
    assert json.loads(lines[-1])["type"] == "settle"
    (env.state / "ledger.jsonl").write_bytes(b"".join(lines[:-1]))
    (env.state / "marker.json").write_bytes(marker_bytes)


def _resume_case(env, writer):
    env.clock.at(10, 0)
    env.start(build_id="b1")
    writer()
    env.clock.at(10, 30)
    env.end("b1")
    marker = env.marker_bytes()
    assert env.finish("b1", "--not-accepted")[0] == 0
    record = (env.records / "b1.json").read_bytes()
    _crash_after_record(env, "b1", marker)
    code, out = env.finish("b1", "--not-accepted")
    assert code == 0, out
    assert (env.records / "b1.json").read_bytes() == record
    return env.settles("b1")


def test_finish_resume_settles_with_the_floor(env):
    (below,) = _resume_case(env, lambda: env.spend(10, 5, 300_000))
    assert below["micro_usd"] == CAP and below["basis"] == "reserved"


def test_finish_resume_above_the_reserve_settles_at_the_cost(tmp_path, monkeypatch):
    env = make_env(tmp_path, monkeypatch)
    (above,) = _resume_case(env, lambda: env.spend(10, 5, 2_000_000))
    assert above["micro_usd"] == 2_000_000 and above["basis"] == "actual"


def test_finish_resume_with_a_reader_reason_settles_unmeasured_at_the_reserve(
    tmp_path, monkeypatch
):
    env = make_env(tmp_path, monkeypatch)
    (bad,) = _resume_case(env, lambda: env.spend_bad_line(10, 5))
    assert bad["basis"] == "unmeasured" and bad["micro_usd"] == CAP


def test_finish_over_cap_settles_at_actual_and_prints_over_estimate(env):
    code, out = _finish_after(env, lambda: env.spend(10, 5, 2_000_000))
    assert code == 0
    (settle,) = env.settles("b1")
    assert settle["basis"] == "actual" and settle["micro_usd"] == 2_000_000
    assert "OVER_ESTIMATE" in out and "reported, not prevented" in out


def test_abort_reads_window_and_settles_at_max_reserve_measured(tmp_path, monkeypatch):
    env = make_env(tmp_path, monkeypatch)
    env.clock.at(10, 0)
    env.start(build_id="b1")
    env.spend(10, 5, 2_000_000)
    env.clock.at(10, 30)
    assert env.abort("b1")[0] == 0
    (settle,) = env.settles("b1")
    assert settle["micro_usd"] == 2_000_000 and settle["basis"] == "actual"
    assert settle["since"] is not None


def test_abort_below_the_reserve_settles_at_the_reserve(env):
    env.clock.at(10, 0)
    env.start(build_id="b1")
    env.spend(10, 5, 300_000)
    env.clock.at(10, 30)
    env.abort("b1")
    (settle,) = env.settles("b1")
    assert settle["micro_usd"] == CAP and settle["basis"] == "reserved"


def test_abort_with_missing_projects_dir_settles_at_reserve(env):
    env.clock.at(10, 0)
    env.start(build_id="b1")
    shutil.rmtree(env.projects)
    env.clock.at(10, 30)
    assert env.abort("b1")[0] == 0
    (settle,) = env.settles("b1")
    assert settle["micro_usd"] == CAP and settle["basis"] == "unmeasured"


def test_abort_settles_reserve_without_marker(env):
    env.clock.at(10, 0)
    env.start(build_id="b1")
    (env.state / "marker.json").unlink()
    assert env.abort("b1")[0] == 0
    (settle,) = env.settles("b1")
    assert settle["micro_usd"] == CAP and settle["reason"] == "NO_MARKER"
    assert settle["since"] is None
    assert env.abort("unknown")[0] != 0


def test_abort_appends_settle_before_deleting_marker(env, monkeypatch):
    env.clock.at(10, 0)
    env.start(build_id="b1")
    env.spend(10, 5, 300_000)

    def boom(_state):
        raise OSError("marker delete failed")

    monkeypatch.setattr(build, "_remove_marker", boom)
    with pytest.raises(OSError):
        env.abort("b1")
    assert len(env.settles("b1")) == 1
    assert env.has_marker()


def test_abort_rerun_after_crash_adds_no_second_settle_or_abort_line(env, monkeypatch):
    env.clock.at(10, 0)
    env.start(build_id="b1")
    env.spend(10, 5, 300_000)
    real = build._remove_marker
    monkeypatch.setattr(build, "_remove_marker", lambda _s: (_ for _ in ()).throw(OSError("x")))
    with pytest.raises(OSError):
        env.abort("b1")
    monkeypatch.setattr(build, "_remove_marker", real)
    assert env.abort("b1")[0] == 0
    assert len(env.settles("b1")) == 1
    assert len((env.state / "aborts.jsonl").read_text().splitlines()) == 1
    assert not env.has_marker()


def test_abort_refuses_when_record_exists_and_names_finish(env):
    env.build_through_end("b1")
    marker = env.marker_bytes()
    assert env.finish("b1", "--not-accepted")[0] == 0
    (env.state / "marker.json").write_bytes(marker)
    code, out = env.abort("b1")
    assert code != 0 and "build finish b1" in out
    assert env.has_marker()


def test_finish_refuses_settle_without_record_and_names_abort(env, monkeypatch):
    env.build_through_end("b1")
    monkeypatch.setattr(build, "_remove_marker", lambda _s: (_ for _ in ()).throw(OSError("x")))
    with pytest.raises(OSError):
        env.abort("b1")
    code, out = env.finish("b1", "--not-accepted")
    assert code != 0 and "build abort b1" in out
    assert not (env.records / "b1.json").exists()


def test_abort_with_unreadable_marker_settles_last_reserve_and_removes_marker(env):
    env.build_done("b1")
    env.clock.at(11, 0)
    env.start(build_id="b2")
    (env.state / "marker.json").write_text("{broken")
    code, _out = env.abort("b1")  # not the last reserve: refuses, marker stays
    assert code != 0 and (env.state / "marker.json").exists()
    assert env.abort("b2")[0] == 0
    (settle,) = env.settles("b2")
    assert settle["reason"] == "NO_MARKER" and settle["micro_usd"] == CAP
    assert not env.has_marker()


def test_end_and_abort_print_stop_session_line(env):
    env.clock.at(10, 0)
    env.start(build_id="b1")
    _code, out = env.end("b1")
    assert "stop the build session first" in out
    _code, out = env.abort("b1")
    assert "stop the build session first" in out


def test_start_refuses_while_a_build_is_unmeasured(env):
    env.clock.at(10, 0)
    env.start(build_id="b1")
    (env.state / "marker.json").unlink()
    assert env.abort("b1")[0] == 0  # NO_MARKER: unmeasured, and never re-read
    before = env.ledger_bytes()
    env.clock.at(11, 0)
    code, out = env.start(build_id="b2")
    assert code != 0 and "b1" in out
    assert "remeasure" in out and "acknowledge" in out
    assert env.ledger_bytes() == before


# ---- approve ----------------------------------------------------------------------------


def test_approve_writes_ledger_header_only_and_empty_aborts(env):
    assert len(env.lines()) == 1 and env.lines()[0]["type"] == "header"
    assert (env.state / "aborts.jsonl").read_text() == ""
    approval = json.loads((env.state / "approval.json").read_text())
    assert approval["ceiling_micro_usd"] == 10_000_000 and approval["cap_micro_usd"] == CAP
    assert approval["price_table_date"] == prices.SOURCE_DATE and approval["estimate_id"] == "est1"
    assert not [p for p in env.state.iterdir() if p.name.startswith(".approve-tmp")]


def test_approve_is_atomic_when_a_move_fails(tmp_path, monkeypatch):
    env = make_env(tmp_path, monkeypatch, approved=False)
    real = os.replace

    def failing(src, dst):
        if os.path.basename(dst) == "ledger.jsonl":
            raise OSError("move failed")
        real(src, dst)

    monkeypatch.setattr(os, "replace", failing)
    with pytest.raises(OSError):
        env.approve()
    assert not (env.state / "approval.json").exists()
    assert not [p for p in env.state.iterdir() if p.name.startswith(".approve-tmp")]


def test_approve_reruns_over_header_only_ledger_with_no_approval(tmp_path, monkeypatch):
    env = make_env(tmp_path, monkeypatch, approved=False)
    real = os.replace

    def failing(src, dst):
        if os.path.basename(dst) == "approval.json":
            raise OSError("move failed")
        real(src, dst)

    monkeypatch.setattr(os, "replace", failing)
    with pytest.raises(OSError):
        env.approve()
    monkeypatch.setattr(os, "replace", real)
    assert (env.state / "ledger.jsonl").exists() and not (env.state / "approval.json").exists()
    code, out = env.approve()
    assert code == 0, out
    assert (env.state / "approval.json").exists() and len(env.lines()) == 1


def test_approve_refuses_over_a_ledger_with_reserve_lines(tmp_path, monkeypatch):
    env = make_env(tmp_path, monkeypatch, approved=False)
    header = {"type": "header", "approved_at": "x", "ceiling_micro_usd": 1, "cap_micro_usd": 1}
    reserve = {"type": "reserve", "id": "b1", "micro_usd": 1, "cwd": "c", "projects_dir": "p"}
    text = json.dumps(header) + "\n" + json.dumps(reserve) + "\n"
    (env.state / "ledger.jsonl").write_text(text)
    code, out = env.approve()
    assert code != 0 and "ask Ramsey" in out and "delete" not in out
    assert (env.state / "ledger.jsonl").read_text() == text
    assert not (env.state / "approval.json").exists()


def test_approve_refuses_over_an_existing_approval(env):
    before = _snapshot(env)
    code, out = env.approve()
    assert code != 0 and "ask Ramsey" in out
    assert _snapshot(env) == before


def _approve_refused(env, **kw):
    code, out = kw.pop("call")(env) if "call" in kw else env.approve(**kw)
    assert code != 0
    assert not (env.state / "approval.json").exists()
    assert not (env.state / "ledger.jsonl").exists()
    return out


def test_approve_refuses_without_tty(tmp_path, monkeypatch):
    env = make_env(tmp_path, monkeypatch, approved=False)
    code, out = env.run(
        "approve",
        "--ceiling-usd",
        "10",
        "--cap-usd",
        "1",
        "--estimate-id",
        "est1",
        stdin=Tty("10", "1", tty=False),
    )
    assert code != 0 and "terminal" in out
    assert not (env.state / "approval.json").exists()


def test_approve_refuses_mistyped_ceiling(tmp_path, monkeypatch):
    env = make_env(tmp_path, monkeypatch, approved=False)
    _approve_refused(env, typed=("11", "1"))


def test_approve_refuses_mistyped_cap(tmp_path, monkeypatch):
    env = make_env(tmp_path, monkeypatch, approved=False)
    _approve_refused(env, typed=("10", "2"))


def test_approve_refuses_cap_above_ceiling(tmp_path, monkeypatch):
    env = make_env(tmp_path, monkeypatch, approved=False)
    out = _approve_refused(env, ceiling="1", cap="2")
    assert "above the ceiling" in out


def test_approve_refuses_unknown_estimate_id(tmp_path, monkeypatch):
    env = make_env(tmp_path, monkeypatch, approved=False)
    _approve_refused(env, estimate="nope")


def test_approve_refuses_unpriced_estimate(tmp_path, monkeypatch):
    env = make_env(tmp_path, monkeypatch, approved=False)
    env.write_estimate("est1", status="unpriced")
    _approve_refused(env)


@pytest.mark.parametrize(
    "text",
    [
        "NaN",
        "nan",
        "Infinity",
        "inf",
        "1e3",
        "1E3",
        "-1",
        "+1",
        "0",
        "0.0",
        "0.0000001",
        "",
        " 1",
        "1.",
        ".5",
        "1,5",
    ],
)
def test_usd_to_micro_refuses_nan_infinity_exponent_negative_zero_and_sub_micro(text):
    with pytest.raises(ValueError):
        build.usd_to_micro(text)


def test_usd_to_micro_accepts_plain_decimals():
    assert build.usd_to_micro("1") == 1_000_000
    assert build.usd_to_micro("0.000001") == 1
    assert build.usd_to_micro("12.5") == 12_500_000


def test_approve_cap_below_estimate_prints_line_and_does_not_refuse(tmp_path, monkeypatch):
    env = make_env(tmp_path, monkeypatch, approved=False)
    env.write_estimate("est1", micro=5_000_000)
    code, out = env.approve(cap="1")
    assert code == 0 and "below the estimate" in out


def test_approve_prints_review_line(tmp_path, monkeypatch):
    env = make_env(tmp_path, monkeypatch, approved=False)
    _code, out = env.approve()
    assert build.REVIEW_LINE in out


# ---- the lock ---------------------------------------------------------------------------


def test_concurrent_starts_admit_only_one(tmp_path, monkeypatch):
    env = make_env(tmp_path, monkeypatch, approved=False)
    assert env.approve(ceiling="1", cap="1")[0] == 0
    barrier = threading.Barrier(2)
    codes: list[int] = []

    def go(build_id):
        barrier.wait()
        codes.append(
            build.main(
                [
                    "start",
                    "t1",
                    "pipeline",
                    "--projects-dir",
                    str(env.projects),
                    "--cwd",
                    env.cwd,
                    "--build-id",
                    build_id,
                ]
            )
        )

    threads = [threading.Thread(target=go, args=(name,)) for name in ("c1", "c2")]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(codes) == [0, 1]
    assert len([x for x in env.lines() if x["type"] == "reserve"]) == 1


class _Events:
    """Records flock, write and fsync calls in order."""

    def __init__(self, monkeypatch, env):
        self.items: list[tuple[str, object]] = []
        real_flock, real_fsync, real_write, real_replace = (
            fcntl.flock,
            os.fsync,
            os.write,
            os.replace,
        )
        self.env = env

        def flock(fd, op):
            self.items.append(("flock", op))
            return real_flock(fd, op)

        def fsync(fd):
            kind = "dir" if stat.S_ISDIR(os.fstat(fd).st_mode) else "file"
            self.items.append(("fsync", kind))
            return real_fsync(fd)

        def write(fd, data):
            try:
                kind = json.loads(bytes(data).decode())["type"]
            except (ValueError, KeyError, TypeError, UnicodeDecodeError):
                kind = None
            if kind is not None:
                self.items.append(("write", kind))
            return real_write(fd, data)

        def replace(src, dst):
            self.items.append(("replace", os.path.basename(dst)))
            return real_replace(src, dst)

        monkeypatch.setattr(fcntl, "flock", flock)
        monkeypatch.setattr(os, "fsync", fsync)
        monkeypatch.setattr(os, "write", write)
        monkeypatch.setattr(os, "replace", replace)

    def check_locked_and_fsynced(self, kind: str) -> None:
        writes = [i for i, item in enumerate(self.items) if item == ("write", kind)]
        assert writes, f"no {kind} line was written"
        at = writes[-1]
        before = self.items[:at]
        locks = [i for i, x in enumerate(before) if x == ("flock", fcntl.LOCK_EX)]
        unlocks = [i for i, x in enumerate(before) if x == ("flock", fcntl.LOCK_UN)]
        assert locks and (not unlocks or locks[-1] > unlocks[-1]), "write outside the lock"
        after = self.items[at + 1 :]
        sync = next((i for i, x in enumerate(after) if x == ("fsync", "file")), None)
        unlock = next((i for i, x in enumerate(after) if x == ("flock", fcntl.LOCK_UN)), None)
        assert sync is not None, "no fsync after the write"
        assert unlock is None or sync < unlock, "unlock before the fsync"


def test_start_takes_exclusive_lock(env, monkeypatch):
    events = _Events(monkeypatch, env)
    assert env.start(build_id="b1")[0] == 0
    assert ("flock", fcntl.LOCK_EX) in events.items
    assert ("flock", fcntl.LOCK_UN) in events.items


def test_approve_and_abort_take_the_exclusive_lock(tmp_path, monkeypatch):
    env = make_env(tmp_path, monkeypatch, approved=False)
    events = _Events(monkeypatch, env)
    assert env.approve()[0] == 0
    assert ("flock", fcntl.LOCK_EX) in events.items
    events.items.clear()
    env.clock.at(10, 0)
    env.start(build_id="b1")
    events.items.clear()
    env.abort("b1")
    assert ("flock", fcntl.LOCK_EX) in events.items


# ---- append discipline ------------------------------------------------------------------


def test_start_reserve_append_is_locked_and_fsynced(env, monkeypatch):
    events = _Events(monkeypatch, env)
    env.start(build_id="b1")
    events.check_locked_and_fsynced("reserve")


def test_finish_settle_append_is_locked_and_fsynced(env, monkeypatch):
    env.build_through_end("b1")
    events = _Events(monkeypatch, env)
    env.finish("b1", "--not-accepted")
    events.check_locked_and_fsynced("settle")


def test_abort_settle_append_is_locked_and_fsynced(env, monkeypatch):
    env.clock.at(10, 0)
    env.start(build_id="b1")
    env.spend(10, 5, 300_000)
    events = _Events(monkeypatch, env)
    env.abort("b1")
    events.check_locked_and_fsynced("settle")


def _unmeasured_last_build(env, spend=300_000):
    """A last-reserved build settled `unmeasured` (LINES_SKIPPED), with a bad file to remove."""
    env.clock.at(10, 0)
    env.start(build_id="b1")
    path = env.spend(10, 5, spend)
    with path.open("a") as handle:
        handle.write("{bad\n")
    env.clock.at(10, 30)
    env.end("b1")
    assert env.finish("b1", "--not-accepted")[0] == 0
    return path


def _fix_bad_line(path):
    path.write_text("".join(x for x in path.read_text().splitlines(keepends=True) if x != "{bad\n"))


def test_remeasure_append_is_locked_and_fsynced(env, monkeypatch):
    path = _unmeasured_last_build(env)
    _fix_bad_line(path)
    events = _Events(monkeypatch, env)
    assert env.remeasure("b1")[0] == 0
    events.check_locked_and_fsynced("settle")


def test_acknowledge_append_is_locked_and_fsynced(env, monkeypatch):
    _unmeasured_last_build(env)
    events = _Events(monkeypatch, env)
    assert env.acknowledge("b1", "2")[0] == 0
    events.check_locked_and_fsynced("settle")


def test_amend_append_is_locked_and_fsynced(env, monkeypatch):
    events = _Events(monkeypatch, env)
    assert env.amend("--ceiling-usd", "20", typed=("20",))[0] == 0
    events.check_locked_and_fsynced("amend")


def test_repair_append_is_locked_and_fsynced(env, monkeypatch):
    with (env.state / "ledger.jsonl").open("ab") as handle:
        handle.write(b'{"type": "res')
    events = _Events(monkeypatch, env)
    dropped = len(b'{"type": "res')
    code, out = env.run("repair", stdin=Tty(str(dropped)))
    assert code == 0, out
    events.check_locked_and_fsynced("repair")


def test_start_reread_settle_append_is_locked_and_fsynced(env, monkeypatch):
    env.build_done("b1", spend_micro=300_000)
    env.spend(10, 45, 2_000_000)  # after b1's end, so the re-read raises the settle
    env.clock.at(11, 0)
    events = _Events(monkeypatch, env)
    assert env.start(build_id="b2")[0] == 0
    writes = [x for x in events.items if x[0] == "write"]
    assert [kind for _, kind in writes] == ["settle", "reserve"]
    events.check_locked_and_fsynced("settle")


def test_approve_fsyncs_each_file_and_the_directory(tmp_path, monkeypatch):
    env = make_env(tmp_path, monkeypatch, approved=False)
    events = _Events(monkeypatch, env)
    assert env.approve()[0] == 0
    assert [x for x in events.items if x[0] == "fsync"].count(("fsync", "file")) >= 3
    assert ("fsync", "dir") in events.items
    last_replace = max(i for i, x in enumerate(events.items) if x[0] == "replace")
    assert events.items.index(("fsync", "dir")) > last_replace
    names = [x[1] for x in events.items if x[0] == "replace"]
    assert names == ["aborts.jsonl", "ledger.jsonl", "approval.json"]


def test_start_writes_marker_only_after_reserve_fsync(env, monkeypatch):
    events = _Events(monkeypatch, env)
    env.start(build_id="b1")
    write = events.items.index(("write", "reserve"))
    sync = next(i for i, x in enumerate(events.items) if i > write and x == ("fsync", "file"))
    marker = events.items.index(("replace", "marker.json"))
    assert write < sync < marker


# ---- torn ledger ------------------------------------------------------------------------


def _tear(env):
    with (env.state / "ledger.jsonl").open("ab") as handle:
        handle.write(b'{"type": "rese')


def test_load_ledger_torn_final_line_raises_torn_and_names_repair(env):
    _tear(env)
    with pytest.raises(build.LedgerDamaged) as info:
        build.load_ledger(env.state)
    assert info.value.torn is True
    assert "build repair" in str(info.value) and "delete" not in str(info.value)


@pytest.mark.parametrize(
    "command", ["start", "finish", "abort", "remeasure", "acknowledge", "amend", "approve"]
)
def test_every_spend_command_refuses_a_torn_ledger_and_names_repair(env, command):
    _tear(env)
    before = _snapshot(env)
    if command == "start":
        code, out = env.start(build_id="b1")
    elif command == "finish":
        code, out = env.finish("b1", "--not-accepted")
    elif command == "abort":
        code, out = env.abort("b1")
    elif command == "remeasure":
        code, out = env.remeasure("b1")
    elif command == "acknowledge":
        code, out = env.acknowledge("b1", "1")
    elif command == "amend":
        code, out = env.amend("--ceiling-usd", "20", typed=("20",))
    else:
        code, out = env.approve()
    assert code != 0
    assert "build repair" in out
    assert _snapshot(env) == before


# ---- preflight --------------------------------------------------------------------------


def test_preflight_lists_each_unmet_condition_and_exits_nonzero_on_empty_state(
    tmp_path, monkeypatch
):
    env = make_env(tmp_path, monkeypatch, approved=False)
    monkeypatch.delenv(harness.HIDDEN_ENV, raising=False)
    shutil.rmtree(env.projects)
    code, out = env.run("preflight", "--projects-dir", str(env.projects))
    assert code != 0
    for needle in ("approval", "hidden test directory", "projects directory"):
        assert needle in out, needle


def test_preflight_zero_on_complete_fixture_state(env):
    code, out = env.run("preflight", "--projects-dir", str(env.projects))
    assert code == 0, out
    assert env.run("preflight")[0] != 0  # no projects dir given: listed as unmet


def test_preflight_and_start_share_one_check_list(env, monkeypatch):
    calls = []
    real = build.check_preconditions

    def spy(state, projects_dir):
        calls.append(projects_dir)
        return real(state, projects_dir)

    monkeypatch.setattr(build, "check_preconditions", spy)
    env.run("preflight", "--projects-dir", str(env.projects))
    env.start(build_id="b1")
    assert len(calls) == 2
