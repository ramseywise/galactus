"""`build recover`: a ledger that cannot be read is replaced by one that counts at least the
whole ceiling as spent. The property under test throughout: recovery never makes room to spend.
"""

from __future__ import annotations

import json
import os

import pytest

from tools.benchmark import build
from tools.benchmark.tests.build_helpers import CAP, CEILING, Tty, make_env

LEDGER = "ledger.jsonl"


@pytest.fixture
def env(tmp_path, monkeypatch):
    return make_env(tmp_path, monkeypatch)


def path(env):
    return env.state / LEDGER


def recover(env, *argv, typed=("stopped", "10"), tty=True):
    return env.run("recover", *argv, stdin=Tty(*typed, tty=tty))


def recovered(env):
    header, line = env.lines()[:2]
    assert header["type"] == "header" and line["type"] == "recovered"
    return line


def damage(env, index=0):
    """Overwrite one whole line with bytes that are not JSON."""
    raws = env.ledger_bytes().splitlines(keepends=True)
    raws[index] = b"#garbage#\n"
    path(env).write_bytes(b"".join(raws))


def snapshot(env):
    return {
        str(p.relative_to(env.state)): p.read_bytes()
        for p in sorted(env.state.rglob("*"))
        if p.is_file() and not p.name.endswith(".lock") and p.name != "lock"
    }


def refused_unchanged(env, text, *argv, **kw):
    before = snapshot(env)
    code, out = recover(env, *argv, **kw)
    assert code != 0, out
    assert text in out
    assert snapshot(env) == before
    return out


def reserve(build_id, micro=CAP):
    return {
        "type": "reserve",
        "id": build_id,
        "micro_usd": micro,
        "cwd": "/w",
        "projects_dir": "/p",
    }


def append(env, *objs):
    with path(env).open("ab") as handle:
        for obj in objs:
            handle.write(obj if isinstance(obj, bytes) else json.dumps(obj).encode() + b"\n")


def ledger_line(env, kind):
    return next(x for x in env.lines() if x["type"] == kind)


# ---- every kind of damage -------------------------------------------------------------------


def _missing(env):
    path(env).unlink()


def _zero(env):
    path(env).write_bytes(b"")


def _middle(env):
    damage(env, 1)


def _header(env):
    damage(env, 0)


def _binary(env):
    path(env).write_bytes(b"\xff\xfe\x00" * 50)


def _deep(env):
    path(env).write_bytes(b"[" * 200_000 + b"\n")


DAMAGES = [_missing, _zero, _middle, _header, _binary, _deep]


@pytest.mark.parametrize("hurt", DAMAGES)
def test_recover_counts_the_ceiling_and_start_is_refused(env, hurt):
    env.build_done("b1")
    hurt(env)
    original = path(env).read_bytes() if path(env).exists() else None
    refused, text = env.start(build_id="b2")
    assert refused != 0
    if "build repair" in text:  # no newline at all: repair cannot help and says what can
        _, text = env.run("repair", stdin=Tty())
    assert "ask Ramsey" in text and "build recover" in text
    code, out = recover(env)
    assert code == 0, out
    assert recovered(env)["micro_usd"] == CEILING
    assert env.ledger().spent() == CEILING
    kept = sorted(env.state.glob("ledger.damaged-*"))
    assert [p.read_bytes() for p in kept] == ([] if original is None else [original])
    assert recovered(env)["kept"] == [p.name for p in kept]
    code, out = env.start(build_id="b2")
    assert code != 0 and "ceiling" in out
    assert not env.has_marker()
    assert not list(env.state.glob(".recover-tmp-*"))


def test_missing_and_empty_ledgers_are_named_as_unread(env):
    env.records.mkdir(exist_ok=True)
    _missing(env)
    _, out = recover(env)
    assert "ledger.jsonl (missing)" in out
    assert recovered(env)["unread_sources"] == ["ledger.jsonl (missing)"]


def test_no_evidence_at_all_still_counts_the_ceiling(env):
    _zero(env)
    assert recover(env)[0] == 0
    line = recovered(env)
    assert line["micro_usd"] == CEILING
    assert line["evidence_micro_usd"] == 0 and line["ids"] == []


# ---- refusals -------------------------------------------------------------------------------


def test_healthy_ledger_is_refused(env):
    refused_unchanged(env, "nothing to recover")


def test_torn_last_line_points_at_repair(env):
    with path(env).open("ab") as handle:
        handle.write(b'{"type": "settle"')
    refused_unchanged(env, "build repair")


def test_torn_last_line_with_other_damage_is_recovered(env):
    env.build_done("b1")
    damage(env, 1)
    with path(env).open("ab") as handle:
        handle.write(b'{"type": "settle"')
    code, out = recover(env)
    assert code == 0, out
    assert recovered(env)["unread_lines"] == 2


def test_no_terminal_is_refused(env):
    _header(env)
    refused_unchanged(env, "terminal", tty=False)


@pytest.mark.parametrize("content", [None, b"{", b"[]"])
def test_unreadable_approval_is_refused(env, content):
    _header(env)
    approval = env.state / build.APPROVAL
    approval.unlink() if content is None else approval.write_bytes(content)
    out = refused_unchanged(env, "ask Ramsey")
    assert "build recover" not in out  # it would send the reader round in a circle


def test_counted_figure_below_the_lowest_is_refused(env):
    _header(env)
    refused_unchanged(env, "can only be higher", "--counted-usd", "9.99")


def test_counted_figure_above_the_lowest_is_used(env):
    _header(env)
    code, out = recover(env, "--counted-usd", "12.50", typed=("stopped", "12.50"))
    assert code == 0, out
    assert recovered(env)["micro_usd"] == 12_500_000


@pytest.mark.parametrize("typed", [("stopped", "11"), ("stopped",), ("yes", "10"), ()])
def test_wrong_typed_confirmation_writes_nothing(env, typed):
    _header(env)
    refused_unchanged(env, "", typed=typed)


def test_ledger_that_cannot_be_opened_is_not_treated_as_damaged(env):
    path(env).chmod(0)
    try:
        if os.access(path(env), os.R_OK):
            pytest.skip("running as a user who can read a mode-0 path")
        code, out = recover(env)
        assert code != 0 and "fix access" in out
    finally:
        path(env).chmod(0o600)
    assert len(env.lines()) == 1
    assert not list(env.state.glob("ledger.damaged-*"))


# ---- each lower bound ------------------------------------------------------------------------


def test_bound_approval_ceiling(env):
    env.build_done("b1")
    damage(env, 0)
    recover(env)
    assert recovered(env)["micro_usd"] == CEILING


def test_bound_readable_amendment(env):
    assert env.amend("--ceiling-usd", "25", typed=("25",))[0] == 0
    damage(env, 0)
    code, out = recover(env, typed=("stopped", "25"))
    assert code == 0, out
    assert recovered(env)["micro_usd"] == 25_000_000


def test_bound_sum_of_evidence(env):
    append(env, *(reserve(f"x{n}") for n in range(12)))
    damage(env, 0)
    code, out = recover(env, typed=("stopped", "13"))  # 12 builds and one unread line
    assert code == 0, out
    line = recovered(env)
    assert line["micro_usd"] == line["evidence_micro_usd"] == 13 * CAP
    assert line["unread_lines"] == 1 and len(line["ids"]) == 12


def test_every_known_build_counts_at_least_the_cap(env):
    append(env, *[reserve(f"c{n}", 1) for n in range(12)])
    damage(env, 0)
    code, out = recover(env, typed=("stopped", "13"))  # twelve builds and the unread header
    assert code == 0, out
    assert recovered(env)["micro_usd"] == 13 * CAP


def test_an_identical_kept_copy_is_counted_once(env):
    append(env, *[b"#garbage#\n"] * 6)
    (env.state / "ledger.damaged-earlier.jsonl").write_bytes(env.ledger_bytes())
    code, out = recover(env)
    assert code == 0, out
    assert recovered(env)["unread_lines"] == 6
    assert recovered(env)["evidence_micro_usd"] == 6 * CAP


def test_bound_earlier_recovery(env):
    _header(env)
    recover(env, "--counted-usd", "40", typed=("stopped", "40"))
    damage(env, 0)
    env.clock.at(11)
    # 40 counted before, plus one cap for the header that cannot be read.
    code, out = recover(env, typed=("stopped", "41"))
    assert code == 0, out
    assert recovered(env)["micro_usd"] == 41_000_000


def test_a_build_above_the_cap_counts_at_its_cost(env):
    env.build_done("b1", spend_micro=3_000_000)
    append(env, *(reserve(f"x{n}") for n in range(9)))
    damage(env, 0)
    code, out = recover(env, typed=("stopped", "13"))
    assert code == 0, out
    assert recovered(env)["evidence_micro_usd"] == 13_000_000


# ---- where evidence comes from ---------------------------------------------------------------


def test_ids_come_from_every_source(env):
    env.build_done("rec1")
    env.clock.at(11)
    assert env.start(build_id="open1")[0] == 0
    (env.records / "rec2-r2.json").write_text(
        json.dumps({"schema": build.SCHEMA_PRICED, "metrics": {}}), encoding="utf-8"
    )
    (env.records / "rec3-r2.json").write_text(
        json.dumps({"schema": "benchmark-record/5", "metrics": {}}), encoding="utf-8"
    )
    (env.records / "old.json").write_text('{"schema": "other"}', encoding="utf-8")
    (env.state / build.ABORTS).write_text('{"id": "AB1"}\n', encoding="utf-8")
    path(env).write_bytes(b"#\n")
    code, out = recover(env)
    assert code == 0, out
    assert recovered(env)["ids"] == ["ab1", "open1", "rec1", "rec2", "rec3"]
    assert "build abort open1" in out


def test_unreadable_sources_are_named(env):
    env.records.mkdir()
    (env.records / "bad.json").write_text("{", encoding="utf-8")
    (env.state / build.ABORTS).write_text("{\n[]\n", encoding="utf-8")
    _zero(env)
    code, out = recover(env)
    assert code == 0, out
    assert recovered(env)["unread_sources"] == [
        "ledger.jsonl (empty)",
        "aborts.jsonl (2 lines)",
        "record bad.json",
    ]
    assert "bad.json" in out


def test_records_directory_that_cannot_be_listed_is_named(env):
    env.records.mkdir()
    _zero(env)
    env.records.chmod(0)
    try:
        if os.access(env.records, os.R_OK):
            pytest.skip("running as a user who can read a mode-0 path")
        assert recover(env)[0] == 0
    finally:
        env.records.chmod(0o700)
    assert "records directory" in recovered(env)["unread_sources"]


def test_missing_records_directory_is_named(env):
    _zero(env)
    assert not env.records.exists()
    code, out = recover(env)
    assert code == 0, out
    assert "records directory (missing)" in out
    assert "records directory (missing)" in recovered(env)["unread_sources"]


def test_unreadable_marker_is_kept_and_moved_out_of_the_way(env):
    env.start(build_id="b1")
    (env.state / build.MARKER).write_bytes(b"{torn")
    _header(env)
    code, out = recover(env)
    assert code == 0, out
    (kept,) = env.state.glob("open-build.damaged-*")
    assert kept.read_bytes() == b"{torn"
    assert not env.has_marker()
    assert build.STOP_SESSION_LINE in out
    assert kept.name in recovered(env)["kept"]


def test_kept_marker_with_a_readable_id_is_evidence_for_the_next_recovery(env):
    env.start(build_id="b1")
    (env.state / build.MARKER).write_text('{"id": "lost1"}', encoding="utf-8")
    _zero(env)
    recover(env)
    assert "lost1" in recovered(env)["ids"]
    for kept in env.state.glob("ledger.damaged-*"):
        kept.unlink()
    _zero(env)
    env.clock.at(11)
    recover(env)
    assert "lost1" in recovered(env)["ids"]


# ---- twice ----------------------------------------------------------------------------------


def test_second_recovery_counts_what_was_spent_after_the_first(env):
    _header(env)
    recover(env)
    env.clock.at(11)
    assert env.amend("--ceiling-usd", "14", typed=("14",))[0] == 0
    env.build_done("n1", start=(11, 0), spend_micro=3_000_000)
    first = env.ledger().spent()
    assert first == CEILING + 3_000_000
    raws = env.ledger_bytes().splitlines(keepends=True)
    path(env).write_bytes(raws[0] + raws[1] + b"".join(raws[3:]) + b"#\n")  # the raise is lost
    env.clock.at(13)
    code, out = recover(env, typed=("stopped", "14"))
    assert code == 0, out
    assert recovered(env)["micro_usd"] == first + CAP
    assert len(list(env.state.glob("ledger.damaged-*"))) == 2


def test_second_recovery_after_total_loss_reads_the_kept_files(env):
    env.build_done("b1")
    damage(env, 0)
    recover(env, "--counted-usd", "30", typed=("stopped", "30"))
    raws = env.ledger_bytes()
    path(env).write_bytes(raws + b"#\n")
    env.clock.at(11)
    assert recover(env, typed=("stopped", "31"))[0] == 0
    _missing(env)
    env.clock.at(12)
    code, out = recover(env, typed=("stopped", "31"))
    assert code == 0, out
    assert recovered(env)["micro_usd"] == 31_000_000
    assert "b1" in recovered(env)["ids"]


def test_same_timestamp_is_refused_and_nothing_is_overwritten(env):
    _header(env)
    recover(env)
    damage(env, 0)
    refused_unchanged(env, "timestamp", typed=("stopped", "11"))


# ---- a crash between the writes --------------------------------------------------------------


def test_crash_between_every_pair_of_writes_then_rerun(env, monkeypatch):
    """Stop at each step in turn; the damaged bytes survive and start stays refused."""

    def prepare(number):
        env.clock.at(10 + number)
        for old in env.state.glob("*damaged-*"):
            old.unlink()
        path(env).write_bytes(b"#damaged#\n")
        (env.state / build.MARKER).write_bytes(b"{torn")

    for number, name in enumerate(("rename", "link", "open", "replace")):
        prepare(number)
        real = getattr(os, name)

        def boom(*args, _real=real, _name=name, **kw):
            if _name != "open" or ".recover-tmp-" in str(args[0]):
                raise OSError("crash")
            return _real(*args, **kw)

        with monkeypatch.context() as patch:
            patch.setattr(build.os, name, boom)
            try:
                code, _ = recover(env, typed=("stopped", "11"))
            except OSError:
                code = 1
        assert code != 0, name
        assert path(env).read_bytes() == b"#damaged#\n", name
        assert not list(env.state.glob(".recover-tmp-*")), name
        assert env.start(build_id="b9")[0] != 0, name
        env.clock.at(10 + number, 30)
        code, out = recover(env, typed=("stopped", "10"))
        assert code == 0, out
        assert recovered(env)["unread_lines"] == 1, name  # an identical kept copy counts once
        assert env.start(build_id="b9")[0] != 0, name


def test_an_existing_temporary_file_is_never_written_over(env):
    damage(env, 0)
    before = env.ledger_bytes()
    stamp = build._now().strftime("%Y%m%dT%H%M%S%fZ")
    other = env.state / f".recover-tmp-{stamp}-{os.getpid()}"
    other.write_bytes(b"not ours")
    code, out = recover(env)
    assert code != 0 and "could not be written" in out
    assert other.read_bytes() == b"not ours"
    assert env.ledger_bytes() == before


def test_ledger_is_not_replaced_when_the_damaged_file_cannot_be_kept(env, monkeypatch):
    _header(env)
    before = env.ledger_bytes()

    def no_links(*_args, **_kw):
        raise PermissionError

    monkeypatch.setattr(build.os, "link", no_links)
    code, out = recover(env)
    assert code != 0 and "could not be kept" in out
    assert env.ledger_bytes() == before


# ---- after a recovery ------------------------------------------------------------------------


def _open_then_recovered(env):
    assert env.start(build_id="b1")[0] == 0
    env.spend(10, 5, 2_000_000)
    env.clock.at(10, 30)
    damage(env, 0)
    code, out = recover(env)
    assert code == 0, out


def test_end_to_end_recover_abort_amend_start(env):
    _open_then_recovered(env)
    code, out = env.start(build_id="b2")
    assert code != 0
    assert "build abort b1" in out and "finish" not in out
    for done in (env.finish("b1", "--not-accepted"), env.remeasure("b1")):
        assert done[0] != 0 and "recovered" in done[1]
    code, out = env.abort("b1")
    assert code == 0, out
    assert not env.has_marker()
    assert env.ledger().spent() == CEILING + 2_000_000
    assert env.start(build_id="b2")[0] != 0
    code, out = env.amend("--ceiling-usd", "12.50", typed=("12.50",))
    assert code == 0, out
    assert "recovered" in out and "below the cap" in out
    assert env.start(build_id="b2")[0] != 0
    code, out = env.amend("--ceiling-usd", "13", typed=("13",))
    assert code == 0, out
    assert "below the cap" not in out
    code, out = env.start(build_id="b2")
    assert code == 0, out


def test_abort_twice_counts_once(env):
    _open_then_recovered(env)
    marker = env.marker_bytes()
    assert env.abort("b1")[0] == 0
    spent = env.ledger().spent()
    code, out = env.abort("b1")
    assert code != 0 and "already counted" in out
    (env.state / build.MARKER).write_bytes(marker)  # a crash before the marker was removed
    assert env.abort("b1")[0] == 0
    assert env.ledger().spent() == spent
    assert len(env.settles("b1")) == 1


def test_recovered_build_without_a_marker_has_nothing_to_abort(env):
    env.build_done("b1")
    damage(env, 0)
    recover(env)
    before = env.ledger_bytes()
    code, out = env.abort("b1")
    assert code != 0 and "already counted" in out
    assert env.ledger_bytes() == before


def test_abort_of_a_recovered_build_whose_record_exists_keeps_the_record(env):
    env.build_through_end("b1", spend_micro=2_000_000)
    marker = env.marker_bytes()
    assert env.finish("b1", "--not-accepted")[0] == 0
    record = (env.records / "b1.json").read_bytes()
    (env.state / build.MARKER).write_bytes(marker)
    damage(env, 0)
    recover(env)
    code, out = env.abort("b1")
    assert code == 0, out
    assert (env.records / "b1.json").read_bytes() == record
    assert env.settles("b1")[0]["micro_usd"] == 2_000_000
    assert not env.has_marker()


def test_abort_of_a_recovered_build_refuses_a_record_it_cannot_read(env):
    env.build_through_end("b1", spend_micro=2_000_000)
    marker = env.marker_bytes()
    assert env.finish("b1", "--not-accepted")[0] == 0
    (env.state / build.MARKER).write_bytes(marker)
    damage(env, 0)
    recover(env)
    (env.records / "b1.json").write_bytes(b"{torn")
    before = env.ledger_bytes()
    code, out = env.abort("b1")
    assert code != 0
    assert "the existing record cannot be read" in out
    assert env.ledger_bytes() == before
    assert (env.records / "b1.json").read_bytes() == b"{torn"
    assert env.has_marker()


def test_unmeasurable_abort_blocks_start_until_acknowledged(env):
    assert env.start(build_id="b1")[0] == 0
    env.spend_bad_line(10, 5)
    env.clock.at(10, 30)
    damage(env, 0)
    recover(env)
    assert env.abort("b1")[0] == 0
    assert env.ledger().unmeasured_ids() == ["b1"]
    assert env.ledger().spent() == CEILING + CAP  # the cap stands in for the lost reserve
    assert env.amend("--ceiling-usd", "50", typed=("50",))[0] == 0
    code, out = env.start(build_id="b2")
    assert code != 0 and "b1" in out
    code, out = env.acknowledge("b1", "3")
    assert code == 0, out
    assert env.ledger().spent() == CEILING + 3_000_000
    assert env.start(build_id="b2")[0] == 0


def test_marker_damaged_after_the_recovery_can_still_be_aborted(env):
    _open_then_recovered(env)
    (env.state / build.MARKER).write_bytes(b"{torn")
    code, out = env.abort("b1")
    assert code == 0, out
    assert env.settles("b1")[0]["basis"] == "unmeasured"
    assert not env.has_marker()


def test_recovered_id_cannot_be_started_again_in_any_letter_case(env):
    env.build_done("b1")
    damage(env, 0)
    recover(env)
    env.amend("--ceiling-usd", "50", typed=("50",))
    before = env.ledger_bytes()
    assert env.start(build_id="b1")[0] != 0
    assert env.start(build_id="B1")[0] != 0
    assert env.ledger_bytes() == before


def test_recovered_id_is_refused_even_when_its_record_is_gone(env):
    env.build_done("b1")
    damage(env, 0)
    recover(env)
    for record in env.records.glob("*.json"):
        record.unlink()
    env.amend("--ceiling-usd", "50", typed=("50",))
    before = env.ledger_bytes()
    code, out = env.start(build_id="b1")
    assert code != 0 and "(recovered)" in out
    assert env.ledger_bytes() == before


def _record(env, name, since):
    env.records.mkdir(exist_ok=True)
    body = {"schema": build.SCHEMA_PRICED, "metrics": {}, "since": since}
    (env.records / name).write_text(json.dumps(body), encoding="utf-8")


@pytest.mark.parametrize(
    ("since", "admitted"),
    [
        ("2026-12-10T09:00:00+00:00", True),
        ("2026-12-10T10:00:00+00:00", False),  # the instant of the recovery is not before it
        ("2026-12-10T11:00:00+00:00", False),
        ("2026-12-10T09:00:00", False),
        (None, False),
        (7, False),
    ],
)
def test_record_the_recovered_ledger_never_saw(env, since, admitted):
    _header(env)
    recover(env)
    env.amend("--ceiling-usd", "50", typed=("50",))
    env.clock.at(12)
    _record(env, "ghost.json", since)
    code, out = env.start(build_id="b2")
    assert (code == 0) is admitted, out


# ---- approve is not a way round ---------------------------------------------------------------


@pytest.fixture
def fresh(tmp_path, monkeypatch):
    return make_env(tmp_path, monkeypatch, approved=False)


@pytest.mark.parametrize(
    "leave",
    [
        lambda e: (e.state / build.MARKER).write_text("{}"),
        lambda e: (e.state / "ledger.damaged-x.jsonl").write_text(""),
        lambda e: (e.state / "open-build.damaged-x.json").write_text(""),
        lambda e: _record(e, "b1.json", None),
        lambda e: (e.records.mkdir(), (e.records / "b1.json").write_text("{")),
    ],
)
def test_approve_refuses_when_an_earlier_run_left_traces(fresh, leave):
    leave(fresh)
    before = snapshot(fresh)
    code, out = fresh.approve()
    assert code != 0 and "ask Ramsey" in out
    assert snapshot(fresh) == before


def test_approve_refuses_when_the_records_directory_cannot_be_listed(fresh):
    fresh.records.mkdir()
    fresh.records.chmod(0)
    try:
        if os.access(fresh.records, os.R_OK):
            pytest.skip("running as a user who can read a mode-0 path")
        code, out = fresh.approve()
    finally:
        fresh.records.chmod(0o700)
    assert code != 0 and "ask Ramsey" in out


def test_approve_ignores_records_that_are_not_priced(fresh):
    fresh.records.mkdir()
    (fresh.records / "old.json").write_text('{"schema": "other"}', encoding="utf-8")
    assert fresh.approve()[0] == 0


# ---- the line itself -------------------------------------------------------------------------


@pytest.fixture
def lined(env):
    env.build_done("b1")
    damage(env, 0)
    recover(env)
    return env


def _settle(build_id):
    return {
        "type": "settle",
        "id": build_id,
        "micro_usd": CAP,
        "measured_micro_usd": None,
        "basis": "unmeasured",
        "since": None,
    }


def _is_damaged(env):
    try:
        env.ledger()
    except build.LedgerDamaged:
        return True
    return False


def test_line_out_of_place_or_twice_is_damage(lined):
    header, line = lined.ledger_bytes().splitlines(keepends=True)
    assert not _is_damaged(lined)
    path(lined).write_bytes(header + line + line)
    assert _is_damaged(lined)
    path(lined).write_bytes(header + line)
    assert lined.amend("--ceiling-usd", "20", typed=("20",))[0] == 0
    amend = lined.ledger_bytes().splitlines(keepends=True)[2]
    path(lined).write_bytes(header + amend)
    assert not _is_damaged(lined)
    path(lined).write_bytes(header + amend + line)
    assert _is_damaged(lined)
    path(lined).write_bytes(line)
    assert _is_damaged(lined)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("at", "yesterday"),
        ("at", "2026-12-10T10:00:00"),
        ("ids", "b1"),
        ("ids", [1]),
        ("ids", ["B1"]),
        ("ids", ["b1", "b1"]),
        ("micro_usd", "10"),
        ("micro_usd", -1),
        ("unread_lines", None),
        ("unread_sources", [None]),
        ("kept", {}),
    ],
)
def test_line_with_a_bad_field_is_damage(lined, field, value):
    header, line = lined.lines()
    path(lined).write_text(json.dumps(header) + "\n" + json.dumps(line | {field: value}) + "\n")
    assert _is_damaged(lined)


def test_reserve_for_a_recovered_id_is_damage(lined):
    before = lined.ledger_bytes()
    append(lined, reserve("new1"))
    assert not _is_damaged(lined)
    path(lined).write_bytes(before)
    append(lined, reserve("B1"))
    assert _is_damaged(lined)


def test_settle_for_a_recovered_id_is_added_and_an_unknown_id_is_damage(lined):
    header, line = lined.ledger_bytes().splitlines(keepends=True)
    append(lined, _settle("b1"))
    assert lined.ledger().spent() == CEILING + CAP
    path(lined).write_bytes(header + line)
    append(lined, _settle("other"))
    assert _is_damaged(lined)
