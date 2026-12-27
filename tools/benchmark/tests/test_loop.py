"""Loop ledger tests. Records and ledgers are built in tmp_path from `record_v3.json`.

Nothing here reads the real `loop.jsonl` or `records/`, and the failure ids are made-up hex.
"""

from __future__ import annotations

import copy
import hashlib
import json
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from tools.benchmark import loop
from tools.benchmark.record import DEFAULT_OUT_DIR, HEADLINE, validate_record

FIXTURES = Path(__file__).parent / "fixtures"
REPO_ROOT = Path(__file__).resolve().parents[3]
BASE = datetime(2026, 12, 10, 10, 0, tzinfo=UTC)
A, B, C = "test:aaaa01", "test:bbbb02", "test:cccc03"
SEED = "seed:0a1b2c"


@pytest.fixture(autouse=True)
def real_files_untouched():
    ledger = loop.DEFAULT_LEDGER
    before = (DEFAULT_OUT_DIR.exists(), ledger.read_bytes() if ledger.exists() else None)
    yield
    after = (DEFAULT_OUT_DIR.exists(), ledger.read_bytes() if ledger.exists() else None)
    assert before == after


class World:
    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.dir = tmp_path / "records"
        self.dir.mkdir()
        self.ledger = tmp_path / "loop.jsonl"
        self.mp = monkeypatch
        self.template = json.loads((FIXTURES / "record_v3.json").read_text(encoding="utf-8"))
        self.clock(BASE + timedelta(days=30))

    def clock(self, when: datetime) -> None:
        self.mp.setattr(loop, "_now", lambda: when)

    def rec(
        self,
        bid: str,
        hour: float,
        kind: str = "accepted",
        *,
        ids: tuple[str, ...] = (),
        turns: int = 3,
        task: str = "t1",
        arm: str = "pipeline",
        seeded: dict | None = None,
        until_hours: float | None = None,
    ) -> dict:
        r = copy.deepcopy(self.template)
        since = BASE + timedelta(hours=hour)
        until = (
            since + timedelta(minutes=30)
            if until_hours is None
            else BASE + timedelta(hours=until_hours)
        )
        r.update(build_id=bid, task=task, arm=arm, since=since.isoformat(), until=until.isoformat())
        r["metrics"][HEADLINE] = turns
        na = r["not_applicable"]
        if kind == "accepted":
            r["acceptance"]["failed_ids"] = []
        elif kind == "fail":
            r.update(accepted=False)
            r["acceptance"].update(passed=False, failed_ids=list(ids))
            del r["metrics"][HEADLINE]
            na[HEADLINE] = "NOT_ACCEPTED"
        elif kind == "refused":
            r.update(accepted=False, score_trust="not-scored", acceptance={"reason": "TIMEOUT"})
            del r["metrics"][HEADLINE]
            na[HEADLINE] = "TIMEOUT"
        elif kind == "notrun":
            r.update(accepted=False, accepted_by="none", score_trust="not-scored")
            del r["acceptance"], r["metrics"][HEADLINE]
            na[HEADLINE] = "ACCEPTANCE_NOT_RUN"
        elif kind == "flag":
            r.update(accepted=False, accepted_by="operator-flag", score_trust="not-scored")
            del r["acceptance"], r["metrics"][HEADLINE]
            na[HEADLINE] = "NOT_ACCEPTED"
        elif kind == "unidentified":
            r.update(accepted=False)
            r["acceptance"].update(passed=False, failed_ids=[])
            del r["metrics"][HEADLINE]
            na[HEADLINE] = "NOT_ACCEPTED"
        if seeded is not None:
            r["seeded_defects"] = seeded
        validate_record(r)
        (self.dir / f"{bid}.json").write_text(json.dumps(r), encoding="utf-8")
        return r

    def run(self, *argv: str) -> int:
        return loop.main(
            [argv[0], "--records-dir", str(self.dir), "--ledger", str(self.ledger), *argv[1:]]
        )

    def append(self, *argv: str) -> int:
        return self.run("append", *argv)

    def change(self, fid: str = A, ref: str = "skills/x@1", *, task="t1", arm="pipeline") -> int:
        return self.append(
            task, arm, fid, "--change-ref", ref, "--change-kind", "skill", "--approved-by", "Ramsey"
        )

    def rows(self) -> list[dict]:
        if not self.ledger.exists():
            return []
        return [json.loads(x) for x in self.ledger.read_text(encoding="utf-8").splitlines() if x]

    def put_rows(self, rows: list[dict]) -> None:
        self.ledger.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")

    def latest(self) -> dict:
        return self.rows()[-1]


@pytest.fixture
def w(tmp_path, monkeypatch) -> World:
    return World(tmp_path, monkeypatch)


def code(capsys) -> str:
    return capsys.readouterr().err


def three_fails(w: World) -> None:
    for n in range(3):
        w.rec(f"f{n}", n, "fail", ids=(A,))


def closed_world(w: World, verdict_turns: tuple[int, int] = (2, 2), base_turns: int = 3) -> None:
    """A,A failures, one accepted base, a change at hour 10, two accepted builds after."""
    w.rec("f0", 0, "fail", ids=(A,))
    w.rec("f1", 1, "fail", ids=(A,))
    w.rec("base", 2, "accepted", turns=base_turns)
    w.clock(BASE + timedelta(hours=10))
    assert w.change() == 0
    w.rec("n1", 11, "accepted", turns=verdict_turns[0])
    w.rec("n2", 12, "accepted", turns=verdict_turns[1])
    w.clock(BASE + timedelta(hours=20))
    assert w.append("t1", "pipeline", A) == 0


# ---- fixture, Makefile ------------------------------------------------------------------------


def test_record_v3_fixture_validates() -> None:
    record = json.loads((FIXTURES / "record_v3.json").read_text(encoding="utf-8"))
    validate_record(record)
    assert record["schema"] == "benchmark-record/3"


def test_makefile_test_target_runs_the_scoped_suite() -> None:
    assert "tools/benchmark/tests" in (REPO_ROOT / "Makefile").read_text(encoding="utf-8")


# ---- conditions (exit 1) ----------------------------------------------------------------------


def test_repeat_without_change_fails_and_two_do_not(w, capsys) -> None:
    w.rec("f0", 0, "fail", ids=(A,))
    w.rec("f1", 1, "fail", ids=(A,))
    assert w.run("check") == 0
    w.rec("f2", 2, "fail", ids=(A,))
    assert w.run("check") == 1
    assert "REPEAT_NO_CHANGE" in code(capsys)


def test_change_dropped(w, capsys) -> None:
    three_fails(w)
    w.clock(BASE + timedelta(hours=10))
    assert w.change() == 0
    row = dict(w.latest(), change_ref=None, change_kind=None, approved_by=None, changed_at=None)
    w.put_rows([*w.rows(), row])
    assert w.run("check") == 1
    assert "CHANGE_DROPPED" in code(capsys)


def test_change_without_approver(w, capsys) -> None:
    three_fails(w)
    w.clock(BASE + timedelta(hours=10))
    w.change()
    w.put_rows([dict(w.latest(), approved_by="")])
    assert w.run("check") == 1
    assert "CHANGE_NO_APPROVER" in code(capsys)


def test_change_with_no_later_record(w, capsys) -> None:
    three_fails(w)
    w.clock(BASE + timedelta(hours=10))
    w.change()
    assert w.latest()["verdict"] == "inconclusive"
    assert w.run("check") == 1
    assert "CHANGE_NO_LATER_RECORD" in code(capsys)


def test_closed_row_passes(w, capsys) -> None:
    closed_world(w)
    assert w.latest()["verdict"] == "confirmed"
    assert w.run("check") == 0
    assert "not keyed: 0" in capsys.readouterr().out


def test_typed_wrong_delta_fails(w, capsys) -> None:
    closed_world(w)
    w.put_rows([dict(w.latest(), delta=-9)])
    assert w.run("check") == 1
    assert "VALUE_MISMATCH" in code(capsys)


def test_typed_next_record_that_is_not_computed_fails(w, capsys) -> None:
    closed_world(w)
    w.rec("n0", 10.5, "accepted", turns=1)  # a cherry-picked build, later than the change
    w.put_rows([dict(w.latest(), next_record="n2")])
    assert w.run("check") == 1
    assert "VALUE_MISMATCH" in code(capsys)


def test_new_records_make_a_row_stale_and_append_refreshes_it(w, capsys) -> None:
    three_fails(w)
    w.clock(BASE + timedelta(hours=10))
    w.change()
    w.rec("f3", 11, "fail", ids=(A,))
    assert w.run("check") == 1
    err = code(capsys)
    assert "VALUE_MISMATCH" in err and "loop append t1 pipeline test:aaaa01" in err


def test_stale_earlier_row_passes_when_latest_is_right(w) -> None:
    closed_world(w)
    stale = dict(w.rows()[0], count=1)
    w.put_rows([stale, *w.rows()])
    assert w.run("check") == 0


def test_changed_at_in_the_future_fails_only_on_changed_at(w, capsys) -> None:
    closed_world(w)  # clock is hour 20; the change was at hour 10, all values correct
    w.clock(BASE + timedelta(hours=5))  # now is before the stored changed_at
    capsys.readouterr()
    assert w.run("check") == 1
    err = code(capsys)
    assert err.count("VALUE_MISMATCH") == 1
    assert "changed_at is in the future or not after the first record" in err


def test_changed_at_not_after_first_record_fails_only_on_changed_at(w, capsys) -> None:
    # changed_at (hour 0.25) is after f0 started but not after it ended (0.5).
    w.rec("f0", 0, "fail", ids=(A,))
    w.clock(BASE + timedelta(hours=0.25))
    assert w.change() == 0
    w.rec("n1", 1, "accepted")
    w.rec("n2", 2, "accepted")
    w.clock(BASE + timedelta(hours=20))
    assert w.append("t1", "pipeline", A) == 0
    capsys.readouterr()
    assert w.run("check") == 1
    err = code(capsys)
    assert err.count("VALUE_MISMATCH") == 1
    assert "changed_at is in the future or not after the first record" in err
    assert "stored" not in err


# ---- refusals (exit 2) ------------------------------------------------------------------------


def test_records_not_found(w, capsys, tmp_path) -> None:
    for command in ("check", "report"):
        assert (
            loop.main([command, "--records-dir", str(tmp_path / "nope"), "--ledger", str(w.ledger)])
            == 2
        )
        assert "RECORDS_NOT_FOUND" in code(capsys)


def test_records_empty_in_check_and_report(w, capsys) -> None:
    for command in ("check", "report"):
        assert w.run(command) == 2
        assert "RECORDS_EMPTY" in code(capsys)


def test_record_unreadable(w, capsys) -> None:
    w.rec("f0", 0, "fail", ids=(A,))
    (w.dir / "bad.json").write_text("{not json", encoding="utf-8")
    assert w.run("check") == 2
    assert "RECORD_UNREADABLE" in code(capsys)


def test_record_missing(w, capsys) -> None:
    closed_world(w)
    w.put_rows([dict(w.latest(), next_record="ghost")])
    assert w.run("check") == 2
    assert "RECORD_MISSING" in code(capsys)


def test_torn_ledger_line_refuses_and_passes_after_removal(w, capsys) -> None:
    closed_world(w)
    good = w.ledger.read_text(encoding="utf-8")
    w.ledger.write_text(good + '{"task": "t1", "ar', encoding="utf-8")
    assert w.run("check") == 2
    assert "LEDGER_UNREADABLE" in code(capsys)
    w.ledger.write_text(good, encoding="utf-8")
    assert w.run("check") == 0


def test_ledger_row_lacking_a_key_refuses(w, capsys) -> None:
    closed_world(w)
    row = dict(w.latest())
    del row["verdict"]
    w.put_rows([row])
    assert w.run("check") == 2
    assert "LEDGER_UNREADABLE" in code(capsys)


def test_append_refuses_a_bad_stored_changed_at_by_name_and_check_still_mismatches(
    w, capsys
) -> None:
    closed_world(w)
    for bad in ("not a time", "2026-12-10T10:00:00"):  # a junk string, then a naive time
        w.put_rows([dict(w.rows()[0], changed_at=bad)])
        before = w.ledger.read_bytes()
        assert w.append("t1", "pipeline", A) == 2
        assert "CHANGED_AT_INVALID" in code(capsys)
        assert w.ledger.read_bytes() == before
        assert w.run("check") == 1  # a bad timestamp string stays a check violation
        assert "VALUE_MISMATCH" in code(capsys)


def test_report_says_which_row_it_could_not_compute(w, capsys) -> None:
    closed_world(w)
    w.put_rows([dict(w.latest(), changed_at="not a time")])
    capsys.readouterr()
    assert w.run("report") == 0
    out = capsys.readouterr().out
    assert "passed over not computed for t1/pipeline/test:aaaa01" in out


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("task", ["t1"]),
        ("task", 7),
        ("arm", None),
        ("failure_id", 5),
        ("count", "3"),
        ("count", True),
        ("delta", "1"),
        ("delta", 1.5),
        ("second_delta", True),
        ("change_ref", ["x"]),
        ("change_kind", 3),
        ("approved_by", 9),
        ("changed_at", 12),
        ("first_seen_record", ["f0"]),
        ("next_record", 4),
        ("verdict", None),
    ],
)
def test_wrong_typed_ledger_field_refuses_in_all_three_commands(w, capsys, field, value) -> None:
    closed_world(w)
    w.put_rows([dict(w.latest(), **{field: value})])
    before = w.ledger.read_bytes()
    for argv in (("check",), ("report",), ("append", "t1", "pipeline", A)):
        assert w.run(*argv) == 2
        err = code(capsys)
        assert "LEDGER_UNREADABLE" in err and "line 1" in err and repr(field) in err
    assert w.ledger.read_bytes() == before


def test_everything_append_writes_is_accepted_as_a_row(w) -> None:
    closed_world(w)
    w.rec("g0", 30, "fail", ids=(B,))
    w.rec("g1", 31, "fail", ids=(B,))
    assert w.append("t1", "pipeline", B) == 0  # a no-change row, nulls throughout
    data, refusals = loop.load_all(w.dir, w.ledger)
    assert not refusals and len(data.rows) == 3  # two from closed_world, one new


def test_failure_unidentified(w, capsys) -> None:
    w.rec("u0", 0, "unidentified")
    assert w.run("check") == 2
    assert "FAILURE_UNIDENTIFIED" in code(capsys)


# ---- the verdict ladder -----------------------------------------------------------------------


def test_v1_no_next_record_is_inconclusive(w) -> None:
    three_fails(w)
    w.clock(BASE + timedelta(hours=10))
    w.change()
    assert w.latest()["next_record"] is None and w.latest()["verdict"] == "inconclusive"


def test_v2_failure_comes_back_is_failed(w) -> None:
    closed_world(w)
    w2 = w
    w2.rec("n3", 5, "fail", ids=(A,))  # before the change: ignored
    w2.clock(BASE + timedelta(hours=10))
    w2.rec("late", 10.5, "fail", ids=(A,))
    w2.put_rows([w2.rows()[0]])
    w2.append("t1", "pipeline", A)
    row = w2.latest()
    assert row["next_record"] == "late" and row["verdict"] == "failed"


def test_v3_one_clean_build_is_trending(w) -> None:
    three_fails(w)
    w.rec("base", 3)
    w.clock(BASE + timedelta(hours=10))
    w.change()
    w.rec("n1", 11, turns=2)
    w.append("t1", "pipeline", A)
    row = w.latest()
    assert row["verdict"] == "trending" and row["second_record"] is None and row["delta"] == -1


def test_v4_failure_gone_but_more_turns_is_trending(w) -> None:
    closed_world(w, verdict_turns=(5, 6), base_turns=3)
    row = w.latest()
    assert (row["delta"], row["second_delta"]) == (2, 3) and row["verdict"] == "trending"


def test_v5_two_clean_builds_is_confirmed(w) -> None:
    closed_world(w, verdict_turns=(2, 4), base_turns=3)
    row = w.latest()
    assert (row["delta"], row["second_delta"]) == (-1, 1) and row["verdict"] == "confirmed"


def test_fix_after_failures_with_no_base_is_confirmed_with_null_deltas(w) -> None:
    three_fails(w)
    w.clock(BASE + timedelta(hours=10))
    w.change()
    w.rec("n1", 11)
    w.rec("n2", 12)
    w.append("t1", "pipeline", A)
    row = w.latest()
    assert row["base_record"] is None and row["delta"] is None and row["second_delta"] is None
    assert row["verdict"] == "confirmed"
    assert w.run("check") == 0


def test_accepted_build_from_before_the_change_is_never_next(w) -> None:
    three_fails(w)
    w.rec("early", 4)
    w.clock(BASE + timedelta(hours=10))
    w.change()
    row = w.latest()
    assert row["base_record"] == "early" and row["next_record"] is None


def test_operator_flag_build_is_passed_over_and_gives_no_delta(w, capsys) -> None:
    three_fails(w)
    w.rec("base", 3, turns=4)
    w.clock(BASE + timedelta(hours=10))
    w.change()
    w.rec("flag", 11, "flag")
    w.rec("n1", 12, turns=2)
    w.append("t1", "pipeline", A)
    assert w.latest()["next_record"] == "n1"
    capsys.readouterr()
    w.run("check")
    assert "passed over: 1" in capsys.readouterr().out


def test_untrusted_record_gives_no_failure_id() -> None:
    record = {
        "accepted_by": "untrusted",
        "accepted": False,
        "acceptance": {"passed": False, "failed_ids": [A], "n": 2, "canary": "clean"},
    }
    assert loop.failure_ids(record) == ([], False)


def test_operator_flag_alone_gives_no_next_record_and_no_delta(w) -> None:
    three_fails(w)
    w.rec("base", 3, turns=4)
    w.clock(BASE + timedelta(hours=10))
    w.change()
    w.rec("flag", 11, "flag")
    w.append("t1", "pipeline", A)
    assert w.latest()["next_record"] is None and w.latest()["delta"] is None


def test_build_spanning_the_change_is_passed_over(w, capsys) -> None:
    three_fails(w)
    w.rec("span", 9, until_hours=11)
    w.clock(BASE + timedelta(hours=10))
    w.change()
    assert w.latest()["next_record"] is None
    capsys.readouterr()
    w.run("check")
    assert "passed over: 1" in capsys.readouterr().out


def test_seed_id_is_not_shown_absent_by_a_build_with_a_seeded_reason(w, capsys) -> None:
    miss = {"caught": 2, "n": 3, "by_dimension": {}, "unmatched": {}, "missed_ids": [SEED]}
    for n in range(3):
        w.rec(f"s{n}", n, seeded=miss)
    w.clock(BASE + timedelta(hours=10))
    row = dict.fromkeys(loop.ROW_KEYS)
    row.update(task="t1", arm="pipeline", failure_id=SEED, count=3, first_seen_record="s0")
    row.update(
        change_ref="spec/x", change_kind="spec", approved_by="Ramsey", verdict="inconclusive"
    )
    row["changed_at"] = (BASE + timedelta(hours=10)).isoformat()
    w.put_rows([row])
    w.rec("after", 11)  # accepted, seeded_defects carries a reason
    assert w.run("check") == 1
    assert "CHANGE_NO_LATER_RECORD" in code(capsys)


# ---- failure ids ------------------------------------------------------------------------------


def test_refusal_reason_counts_as_a_reason_id_per_task(w, capsys) -> None:
    w.rec("r0", 0, "refused", task="t1")
    w.rec("r1", 1, "refused", task="t2")
    data, refusals = loop.load_all(w.dir, w.ledger)
    assert not refusals
    assert set(data.keys_with_records()) == {
        ("t1", "pipeline", "reason:TIMEOUT"),
        ("t2", "pipeline", "reason:TIMEOUT"),
    }


def test_scored_not_accepted_and_operator_flag_give_no_reason_id(w) -> None:
    w.rec("f0", 0, "fail", ids=(A,))
    w.rec("fl", 1, "flag")
    data, _ = loop.load_all(w.dir, w.ledger)
    assert set(data.keys_with_records()) == {("t1", "pipeline", A)}


def test_acceptance_not_run_has_a_derived_id(w) -> None:
    w.rec("n0", 0, "notrun")
    data, _ = loop.load_all(w.dir, w.ledger)
    assert set(data.keys_with_records()) == {("t1", "pipeline", "reason:ACCEPTANCE_NOT_RUN")}


def test_same_id_in_two_tasks_and_two_arms_is_counted_apart(w, capsys) -> None:
    w.rec("a0", 0, "fail", ids=(A,), task="t1")
    w.rec("a1", 1, "fail", ids=(A,), task="t2")
    w.rec("a2", 2, "fail", ids=(A,), task="t1", arm="unaided-request")
    w.rec("a3", 3, "fail", ids=(A,), task="t1")
    data, _ = loop.load_all(w.dir, w.ledger)
    counts = {k: len(v) for k, v in data.keys_with_records().items()}
    assert counts == {
        ("t1", "pipeline", A): 2,
        ("t2", "pipeline", A): 1,
        ("t1", "unaided-request", A): 1,
    }
    assert w.run("check") == 0  # none reaches three on its own


def test_v2_record_is_counted_not_keyed(w, capsys) -> None:
    (w.dir / "old2.json").write_text((FIXTURES / "record_v2.json").read_text(encoding="utf-8"))
    w.rec("f0", 0, "fail", ids=(A,))
    assert w.run("check") == 0
    assert "not keyed: 1" in capsys.readouterr().out


def test_run_eval_record_is_neither_a_build_nor_not_keyed(w, capsys) -> None:
    w.rec("f0", 0, "fail", ids=(A,))
    text = (FIXTURES / "record_v4_run_eval.json").read_text(encoding="utf-8")
    (w.dir / f"{json.loads(text)['build_id']}.json").write_text(text, encoding="utf-8")
    for command in ("check", "report"):
        assert w.run(command) == 0
        assert "not keyed: 0" in capsys.readouterr().out


# ---- append -----------------------------------------------------------------------------------


def test_append_writes_recomputed_values(w) -> None:
    three_fails(w)
    assert w.append("t1", "pipeline", A) == 0
    row = w.latest()
    assert list(row) == list(loop.ROW_KEYS)
    assert row["count"] == 3 and row["first_seen_record"] == "f0"
    assert row["change_ref"] is None and row["verdict"] == "inconclusive"


def test_append_refuses_when_it_cannot_compute(w, capsys) -> None:
    w.rec("f0", 0, "fail", ids=(A,))
    assert w.append("t1", "pipeline", B) == 2
    assert "FAILURE_NOT_FOUND" in code(capsys)
    assert not w.ledger.exists()
    assert w.append("t1", "pipeline", "not-an-id") == 2
    assert not w.ledger.exists()


def test_append_refuses_on_unreadable_records(w, capsys) -> None:
    w.rec("f0", 0, "fail", ids=(A,))
    (w.dir / "bad.json").write_text("nope", encoding="utf-8")
    assert w.append("t1", "pipeline", A) == 2
    assert not w.ledger.exists()


def test_refresh_keeps_change_fields_and_changed_at(w) -> None:
    closed_world(w)
    first = w.rows()[0]
    w.clock(BASE + timedelta(days=5))
    assert w.append("t1", "pipeline", A) == 0
    last = w.latest()
    for name in ("change_ref", "change_kind", "approved_by", "changed_at"):
        assert last[name] == first[name]
    assert len(w.rows()) == 3


def test_a_new_change_gets_a_new_changed_at(w) -> None:
    closed_world(w)
    w.clock(BASE + timedelta(days=5))
    assert w.change(ref="skills/x@2") == 0
    assert w.latest()["changed_at"] == (BASE + timedelta(days=5)).isoformat(timespec="seconds")


def test_change_on_a_seed_id_is_refused_and_writes_nothing(w, capsys) -> None:
    miss = {"caught": 2, "n": 3, "by_dimension": {}, "unmatched": {}, "missed_ids": [SEED]}
    w.rec("s0", 0, seeded=miss)
    assert w.change(SEED) == 2
    assert "SEED_NOT_MEASURABLE" in code(capsys)
    assert not w.ledger.exists()


def test_a_partial_change_is_refused(w, capsys) -> None:
    w.rec("f0", 0, "fail", ids=(A,))
    assert w.append("t1", "pipeline", A, "--change-ref", "x") == 2
    assert "APPEND_ARGS" in code(capsys)
    assert not w.ledger.exists()


# ---- report -----------------------------------------------------------------------------------


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_report_lists_a_repeated_fixture_failure(w, capsys) -> None:
    w.rec("f0", 0, "fail", ids=(A,))
    w.rec("f1", 1, "fail", ids=(A,))
    w.rec("one", 2, "fail", ids=(B,))
    assert w.run("report") == 0
    out = capsys.readouterr().out
    assert A in out and "count=2" in out and "f0" in out and "f1" in out and "until" in out
    assert B not in out


def test_report_lists_none_when_a_row_names_it(w, capsys) -> None:
    closed_world(w)
    capsys.readouterr()
    assert w.run("report") == 0
    out = capsys.readouterr().out
    assert A not in out and "none" in out


def test_report_refuses_on_unreadable_inputs(w, capsys, tmp_path) -> None:
    assert (
        loop.main(["report", "--records-dir", str(tmp_path / "nope"), "--ledger", str(w.ledger)])
        == 2
    )
    w.rec("f0", 0, "fail", ids=(A,))
    w.ledger.write_text("garbage\n", encoding="utf-8")
    assert w.run("report") == 2
    assert "LEDGER_UNREADABLE" in code(capsys)


def test_report_writes_nothing(w, tmp_path) -> None:
    skill = tmp_path / "SKILL.md"
    skill.write_text("a skill\n", encoding="utf-8")
    closed_world(w)
    w.rec("g0", 30, "fail", ids=(B,))
    w.rec("g1", 31, "fail", ids=(B,))
    before = (sha(w.ledger), sha(skill), sorted(p.name for p in w.dir.iterdir()))
    assert w.run("report") == 0
    assert (sha(w.ledger), sha(skill), sorted(p.name for p in w.dir.iterdir())) == before


def test_command_line_entry_point_exits_2_on_an_absent_directory(tmp_path) -> None:
    done = subprocess.run(
        [
            "uv",
            "run",
            "python",
            "-m",
            "tools.benchmark.loop",
            "check",
            "--records-dir",
            str(tmp_path / "x"),
            "--ledger",
            str(tmp_path / "l.jsonl"),
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 2 and "RECORDS_NOT_FOUND" in done.stderr
