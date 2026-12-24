"""Step 3 of the ledger plan: the start re-read, remeasure, acknowledge, amend, repair."""

from __future__ import annotations

import json
import os

import pytest

from prototyper import prices
from tools.benchmark import build
from tools.benchmark.tests.build_helpers import CAP, OTHER_MODEL, Tty, make_env

UNPRICED_USAGE = {
    "input_tokens": 10,
    "output_tokens": 10,
    "cache_creation_input_tokens": 0,
    "cache_read_input_tokens": 0,
}


@pytest.fixture
def env(tmp_path, monkeypatch):
    return make_env(tmp_path, monkeypatch)


def _ledger(env):
    return build.load_ledger(env.state)


def _finish_clean(env, build_id="b1", end=(10, 30)):
    env.clock.at(*end)
    assert env.end(build_id)[0] == 0
    assert env.finish(build_id, "--not-accepted")[0] == 0


def _unmeasured_bad_line(env, build_id="b1", start=(10, 0)):
    """A build whose window has an unparseable line: LINES_SKIPPED, settled `unmeasured`."""
    env.clock.at(*start)
    assert env.start(build_id=build_id)[0] == 0
    env.spend_bad_line(start[0], start[1] + 5)
    _finish_clean(env, build_id, (start[0], start[1] + 30))


def _unmeasured_unpriced(env, build_id="b1", start=(10, 0)):
    """A build that only used an unpriced model: `unmeasured`, no lower bound, window clean."""
    env.clock.at(*start)
    assert env.start(build_id=build_id)[0] == 0
    env.spend(start[0], start[1] + 5, 100_000, model=OTHER_MODEL, usage=UNPRICED_USAGE)
    _finish_clean(env, build_id, (start[0], start[1] + 30))


def _drop_bad_lines(env):
    for path in env.projects.glob("*.jsonl"):
        keep = [x for x in path.read_text().splitlines(keepends=True) if not x.startswith("{not")]
        path.write_text("".join(keep))


def _add_bad_line(env):
    first = sorted(env.projects.glob("*.jsonl"))[0]
    with first.open("a") as handle:
        handle.write("{not json\n")


def _other_dir(env, name="other-projects"):
    path = env.projects.parent / name
    path.mkdir(exist_ok=True)
    return path


# ---- FG-1: a start whose re-read cannot price the previous build refuses ----------------------


@pytest.mark.parametrize("prev", ["measured", "unmeasured"])
@pytest.mark.parametrize("kind", ["reader_reason", "wrong_projects_dir", "no_matching_records"])
def test_start_refuses_when_reread_of_previous_build_cannot_price_it(env, kind, prev):
    if prev == "measured":
        env.build_done("b1")
    elif kind == "no_matching_records":
        env.clock.at(10, 0)
        assert env.start(build_id="b1")[0] == 0
        _finish_clean(env)
    else:
        _unmeasured_bad_line(env)
    opts = {}
    if kind == "reader_reason" and prev == "measured":
        _add_bad_line(env)
    elif kind == "wrong_projects_dir":
        opts["projects_dir"] = str(_other_dir(env))
    elif kind == "no_matching_records" and prev == "measured":
        for path in env.projects.glob("*.jsonl"):
            path.unlink()
    env.clock.at(11, 0)
    before = env.ledger_bytes()
    code, out = env.start(build_id="b2", **opts)
    assert code != 0
    assert "re-run `start`" in out
    assert "build remeasure b1" in out
    assert "build acknowledge b1" in out
    assert env.ledger_bytes() == before
    assert not env.has_marker()


def test_remeasure_allowed_for_last_build_after_start_refused_then_start_admits(env):
    _unmeasured_bad_line(env)
    env.clock.at(11, 0)
    assert env.start(build_id="b2")[0] != 0
    _drop_bad_lines(env)
    code, out = env.remeasure("b1", until="2026-12-10T11:00:00+00:00")
    assert code == 0, out
    assert env.settles("b1")[-1]["basis"] == "remeasured"
    code, out = env.start(build_id="b2")
    assert code == 0, out


def test_acknowledge_clears_a_start_reread_refusal_then_start_admits(env):
    _unmeasured_bad_line(env)
    env.clock.at(11, 0)
    assert env.start(build_id="b2")[0] != 0
    code, out = env.acknowledge("b1", "2")
    assert code == 0, out
    env.spend(11, 5, 100_000)
    env.clock.at(11, 10)
    code, out = env.start(build_id="b2")
    assert code == 0, out


def test_acknowledge_refuses_when_the_window_can_be_priced(env):
    env.build_done("b1")
    env.clock.at(11, 0)
    before = env.ledger_bytes()
    code, out = env.acknowledge("b1", "2")
    assert code != 0 and "build remeasure b1" in out
    assert env.ledger_bytes() == before


def test_acknowledge_then_start_admits(env):
    _unmeasured_bad_line(env)
    env.clock.at(11, 0)
    assert env.acknowledge("b1", "2")[0] == 0
    env.spend(11, 5, 100_000)
    env.clock.at(11, 10)
    code, out = env.start(build_id="b2")
    assert code == 0, out
    settles = env.settles("b1")
    assert [x["basis"] for x in settles] == ["unmeasured", "operator-stated", "operator-stated"]


def test_start_reread_never_lowers(env):
    env.build_done("b1", spend_micro=300_000)
    env.spend(10, 45, 200_000)  # after the end: measured 500k, below the 1 USD already counted
    env.clock.at(11, 0)
    assert env.start(build_id="b2")[0] == 0
    assert [x["micro_usd"] for x in env.settles("b1")] == [CAP]
    assert _ledger(env).largest("b1") == CAP


def test_start_rereads_an_operator_stated_build_only_from_closed_at(env):
    _unmeasured_unpriced(env)
    env.spend(10, 50, 500_000)  # before the acknowledgement: covered by the typed figure
    env.clock.at(11, 0)
    assert env.acknowledge("b1", "2")[0] == 0
    env.spend(11, 5, 300_000)  # after it: added
    env.clock.at(11, 10)
    code, out = env.start(build_id="b2")
    assert code == 0, out
    last = env.settles("b1")[-1]
    assert last["basis"] == "operator-stated"
    assert last["micro_usd"] == 2_300_000
    assert last["closed_at"] == "2026-12-10T11:10:00+00:00"


def test_acknowledge_closed_at_reread_not_double_counted_when_start_refuses_at_cap_then_reruns(
    tmp_path, monkeypatch
):
    env = make_env(tmp_path, monkeypatch, approved=False)
    assert env.approve(ceiling="3", cap="1")[0] == 0
    _unmeasured_unpriced(env)
    env.clock.at(11, 0)
    assert env.acknowledge("b1", "2")[0] == 0
    env.spend(11, 5, 800_000)
    env.clock.at(11, 10)
    code, out = env.start(build_id="b2")
    assert code != 0 and "ceiling exhausted" in out
    assert _ledger(env).spent() == 2_800_000
    env.spend(11, 15, 100_000)
    env.clock.at(11, 20)
    code, out = env.start(build_id="b2")
    assert code != 0 and "ceiling exhausted" in out
    assert _ledger(env).spent() == 2_900_000  # the 800k is not counted a second time


def test_start_refuses_when_post_acknowledge_reread_cannot_price_and_names_three_exits(env):
    _unmeasured_unpriced(env)
    env.clock.at(11, 0)
    assert env.acknowledge("b1", "2")[0] == 0
    env.spend_bad_line(11, 5)
    env.clock.at(11, 10)
    before = env.ledger_bytes()
    code, out = env.start(build_id="b2")
    assert code != 0
    assert "re-run `start`" in out and "build remeasure b1" in out and "build acknowledge b1" in out
    assert env.ledger_bytes() == before


def _acknowledged_at_eleven(env):
    _unmeasured_unpriced(env)
    env.clock.at(11, 0)
    assert env.acknowledge("b1", "2")[0] == 0
    env.clock.at(11, 10)


def test_start_admits_when_nothing_was_written_since_the_acknowledgement(env):
    _acknowledged_at_eleven(env)
    before = env.settles("b1")
    code, out = env.start(build_id="b2")
    assert code == 0, out
    assert env.settles("b1") == before  # nothing appended: closed_at and the figure stand


def test_remeasure_of_a_quiet_window_appends_nothing_so_later_spend_is_still_counted(env):
    _acknowledged_at_eleven(env)
    before = env.ledger_bytes()
    code, out = env.remeasure("b1", until="2026-12-10T23:00:00+00:00")
    assert code == 0 and "no new spend" in out and "NO_MARKER" not in out
    assert env.ledger_bytes() == before
    env.spend(11, 15, 100_000)
    env.clock.at(11, 20)
    assert env.start(build_id="b2")[0] == 0
    assert env.settles("b1")[-1]["micro_usd"] == 2_100_000


def test_a_quiet_window_still_refuses_when_the_projects_directory_is_gone(env):
    _acknowledged_at_eleven(env)
    env.projects.rename(env.projects.with_name("moved"))
    before = env.ledger_bytes()
    assert env.start(build_id="b2")[0] != 0
    assert env.ledger_bytes() == before


def test_a_quiet_window_still_refuses_when_a_transcript_cannot_be_read(env):
    _acknowledged_at_eleven(env)
    sealed = env.projects / "sealed"
    sealed.mkdir()
    sealed.chmod(0)
    try:
        if os.access(sealed, os.R_OK):
            pytest.skip("running as a user who can read a mode-0 directory")
        before = env.ledger_bytes()
        assert env.start(build_id="b2")[0] != 0
        assert env.ledger_bytes() == before
    finally:
        sealed.chmod(0o755)


def test_a_quiet_window_still_refuses_from_another_directory(env, tmp_path):
    _acknowledged_at_eleven(env)
    empty = tmp_path / "empty"
    empty.mkdir()
    before = env.ledger_bytes()
    assert env.start(build_id="b2", projects_dir=str(empty))[0] != 0
    assert env.ledger_bytes() == before


def test_an_empty_window_on_an_unacknowledged_build_still_refuses(env):
    _unmeasured_unpriced(env)
    for path in env.projects.rglob("*.jsonl"):
        path.unlink()
    env.clock.at(11, 0)
    before = env.ledger_bytes()
    assert env.start(build_id="b2")[0] != 0
    assert env.ledger_bytes() == before


def test_second_acknowledge_closes_the_window_anew(env):
    _unmeasured_unpriced(env)
    env.clock.at(11, 0)
    assert env.acknowledge("b1", "2")[0] == 0
    env.spend_bad_line(11, 5)
    env.clock.at(11, 10)
    assert env.start(build_id="b2")[0] != 0
    assert env.acknowledge("b1", "3")[0] == 0
    last = env.settles("b1")[-1]
    assert last["micro_usd"] == 3_000_000 and last["closed_at"] == "2026-12-10T11:10:00+00:00"
    env.spend(11, 15, 100_000)
    env.clock.at(11, 20)
    code, out = env.start(build_id="b2")
    assert code == 0, out
    assert env.settles("b1")[-1]["micro_usd"] == 3_100_000


def test_start_after_no_marker_build_does_not_reread_an_older_build(env):
    env.build_done("b1")
    env.clock.at(11, 0)
    assert env.start(build_id="b2")[0] == 0
    (env.state / "marker.json").unlink()
    assert env.abort("b2")[0] == 0  # NO_MARKER: since is null
    env.spend(11, 10, 3_000_000)  # inside b2's wall time; a re-read of b1 from 10:00 would add it
    assert env.acknowledge("b2", "1")[0] == 0
    env.clock.at(12, 0)
    before = env.settles("b1")
    code, out = env.start(build_id="b3")
    assert code == 0, out
    assert env.settles("b1") == before


def test_start_reread_targets_only_the_last_reserve_line(env):
    env.build_done("b1")
    env.build_done("b2", start=(11, 0), spend_micro=2_000_000)
    env.spend(11, 45, 500_000)
    env.clock.at(12, 0)
    code, out = env.start(build_id="b3")
    assert code == 0, out
    assert len(env.settles("b1")) == 1
    assert env.settles("b2")[-1]["micro_usd"] == 2_500_000


def test_start_rereads_previous_build_and_appends_higher_settle(env):
    env.build_done("b1", spend_micro=300_000)
    env.spend(10, 45, 2_000_000)  # stamped after the previous end
    env.clock.at(11, 0)
    code, out = env.start(build_id="b2")
    assert code == 0, out
    last = env.settles("b1")[-1]
    assert last["basis"] == "remeasured"
    assert last["micro_usd"] == 2_300_000 and last["measured_micro_usd"] == 2_300_000


# ---- remeasure --------------------------------------------------------------------------------


def test_remeasure_that_prices_whole_window_clears_unmeasured(env):
    _unmeasured_bad_line(env)
    assert _ledger(env).unmeasured_ids() == ["b1"]
    _drop_bad_lines(env)
    code, out = env.remeasure("b1", until="2026-12-10T11:00:00+00:00")
    assert code == 0, out
    assert _ledger(env).unmeasured_ids() == []
    assert env.settles("b1")[-1]["basis"] == "remeasured"


def test_remeasure_appends_higher_settle_and_spent_uses_largest(env):
    env.build_done("b1", spend_micro=300_000)
    env.spend(10, 45, 2_000_000)
    code, out = env.remeasure("b1", until="2026-12-10T11:00:00+00:00")
    assert code == 0, out
    assert env.settles("b1")[-1]["micro_usd"] == 2_300_000
    assert _ledger(env).spent() == 2_300_000


def test_remeasure_never_lowers(env):
    env.clock.at(10, 0)
    assert env.start(build_id="b1")[0] == 0
    env.spend(10, 5, 1_500_000, session="one")
    env.spend(10, 20, 1_500_000, session="one")
    _finish_clean(env)
    assert env.settles("b1")[-1]["micro_usd"] == 3_000_000
    code, out = env.remeasure("b1", until="2026-12-10T10:10:00+00:00")
    assert code == 0, out
    last = env.settles("b1")[-1]
    assert last["measured_micro_usd"] == 1_500_000 and last["micro_usd"] == 3_000_000
    assert _ledger(env).spent() == 3_000_000


def test_remeasure_refuses_after_later_reserve_and_names_acknowledge(env):
    env.build_done("b1")
    env.clock.at(11, 0)
    assert env.start(build_id="b2")[0] == 0
    before = env.ledger_bytes()
    code, out = env.remeasure("b1", until="2026-12-10T11:30:00+00:00")
    assert code != 0 and "build acknowledge b1" in out
    assert env.ledger_bytes() == before


def test_remeasure_refuses_a_cwd_or_projects_dir_that_differs_from_the_reserve(env, tmp_path):
    env.build_done("b1")
    before = env.ledger_bytes()
    other = _other_dir(env)
    code, out = env.remeasure("b1", projects_dir=str(other))
    assert code != 0 and str(tmp_path) not in out
    code, out = env.remeasure("b1", cwd=str(other))
    assert code != 0 and str(tmp_path) not in out
    assert env.ledger_bytes() == before


# ---- acknowledge ------------------------------------------------------------------------------


def test_acknowledge_clears_unmeasured_and_never_lowers(env):
    _unmeasured_bad_line(env)
    env.clock.at(11, 0)
    assert env.acknowledge("b1", "2")[0] == 0
    assert _ledger(env).unmeasured_ids() == []
    last = env.settles("b1")[-1]
    assert last["basis"] == "operator-stated" and last["micro_usd"] == 2_000_000
    assert last["reason"] and last["closed_at"] == "2026-12-10T11:00:00+00:00"
    assert env.acknowledge("b1", "1")[0] == 0
    assert env.settles("b1")[-1]["micro_usd"] == 2_000_000


def test_acknowledge_refuses_without_tty(env):
    _unmeasured_bad_line(env)
    before = env.ledger_bytes()
    code, out = env.run("acknowledge", "b1", "--usd", "2", stdin=Tty("2", tty=False))
    assert code != 0 and "terminal" in out
    assert env.ledger_bytes() == before


def test_acknowledge_refuses_a_figure_below_the_measured_lower_bound(env):
    env.clock.at(10, 0)
    assert env.start(build_id="b1")[0] == 0
    env.spend(10, 5, 2_000_000, session="one")
    env.spend(10, 6, 100_000, model=OTHER_MODEL, usage=UNPRICED_USAGE, session="one")
    _finish_clean(env)
    assert env.settles("b1")[-1]["measured_micro_usd"] == 2_000_000
    before = env.ledger_bytes()
    code, out = env.acknowledge("b1", "1")
    assert code != 0 and "lower bound" in out
    assert env.ledger_bytes() == before
    assert env.acknowledge("b1", "3")[0] == 0


def test_acknowledge_refuses_a_mistyped_figure(env):
    _unmeasured_bad_line(env)
    before = env.ledger_bytes()
    code, _out = env.acknowledge("b1", "2", typed="3")
    assert code != 0
    assert env.ledger_bytes() == before


def test_acknowledge_takes_usd_not_micro_usd(env):
    _unmeasured_bad_line(env)
    code, out = env.acknowledge("b1", "1000")
    assert code == 0, out
    assert env.settles("b1")[-1]["micro_usd"] == 1_000_000_000
    assert "1000.000000 USD" in out


# ---- amend ------------------------------------------------------------------------------------


def test_amend_raises_ceiling_keeps_every_line_and_resets_nothing(env):
    env.build_done("b1")
    before, spent = env.ledger_bytes(), _ledger(env).spent()
    code, out = env.amend("--ceiling-usd", "20", typed=("20",))
    assert code == 0, out
    after = env.ledger_bytes()
    assert after.startswith(before) and len(after.splitlines()) == len(before.splitlines()) + 1
    line = json.loads(after.splitlines()[-1])
    assert line["type"] == "amend" and line["ceiling_micro_usd"] == 20_000_000
    assert _ledger(env).spent() == spent


@pytest.mark.parametrize("figure", ["10", "5"])
def test_amend_refuses_equal_or_lower_ceiling(env, figure):
    before = env.ledger_bytes()
    code, out = env.amend("--ceiling-usd", figure, typed=(figure,))
    assert code != 0 and "can only go up" in out
    assert env.ledger_bytes() == before


def test_amend_refuses_without_tty(env):
    before = env.ledger_bytes()
    code, out = env.run("amend", "--ceiling-usd", "20", stdin=Tty("20", tty=False))
    assert code != 0 and "terminal" in out
    assert env.ledger_bytes() == before


def test_amend_refuses_a_mistyped_figure(env):
    before = env.ledger_bytes()
    code, _out = env.amend("--ceiling-usd", "20", typed=("21",))
    assert code != 0
    assert env.ledger_bytes() == before


def test_amend_refuses_no_options(env):
    before = env.ledger_bytes()
    code, out = env.amend()
    assert code != 0 and "at least one" in out
    assert env.ledger_bytes() == before


def test_amend_restamp_updates_effective_price_date_and_start_admits(env, monkeypatch):
    monkeypatch.setattr(prices, "SOURCE_DATE", "2099-01-01")
    assert env.start(build_id="b1")[0] != 0
    code, out = env.amend("--restamp-price-date", typed=("2099-01-01",))
    assert code == 0, out
    assert "2099-01-01" in out and "vendor prices" in out
    assert _ledger(env).effective()["price_table_date"] == "2099-01-01"
    code, out = env.start(build_id="b1")
    assert code == 0, out


def test_amend_restamp_refuses_when_date_already_current(env):
    before = env.ledger_bytes()
    code, out = env.amend("--restamp-price-date", typed=(prices.SOURCE_DATE,))
    assert code != 0 and "nothing to restamp" in out
    assert env.ledger_bytes() == before


def test_amend_estimate_id_refuses_unknown_or_unpriced_estimate(env):
    env.write_estimate("unpriced-one", status="unpriced")
    before = env.ledger_bytes()
    for estimate in ("no-such-estimate", "unpriced-one"):
        code, out = env.amend("--estimate-id", estimate)
        assert code != 0 and "missing or unpriced" in out
    assert env.ledger_bytes() == before


def test_amend_new_estimate_clears_missing_estimate_refusal_then_start_admits(env):
    (env.state / "estimates" / "est1.json").unlink()
    assert env.start(build_id="b1")[0] != 0
    env.write_estimate("est2")
    code, out = env.amend("--estimate-id", "est2")
    assert code == 0, out
    assert _ledger(env).effective()["estimate_id"] == "est2"
    code, out = env.start(build_id="b1")
    assert code == 0, out


def test_amend_never_changes_the_cap_or_approval_json(env):
    approval = (env.state / "approval.json").read_bytes()
    header = env.ledger_bytes().splitlines()[0]
    assert env.amend("--ceiling-usd", "20", typed=("20",))[0] == 0
    assert (env.state / "approval.json").read_bytes() == approval
    assert env.ledger_bytes().splitlines()[0] == header
    assert env.start(build_id="b1")[0] == 0
    assert next(x for x in env.lines() if x["type"] == "reserve")["micro_usd"] == CAP


def test_exhausted_ceiling_then_amend_then_start_admits_with_spent_kept(tmp_path, monkeypatch):
    env = make_env(tmp_path, monkeypatch, approved=False)
    assert env.approve(ceiling="1", cap="1")[0] == 0
    env.build_done("b1")
    env.clock.at(11, 0)
    assert env.start(build_id="b2")[0] != 0
    assert env.amend("--ceiling-usd", "3", typed=("3",))[0] == 0
    assert _ledger(env).spent() == CAP
    code, out = env.start(build_id="b2")
    assert code == 0, out
    assert _ledger(env).spent() == 2 * CAP


# ---- repair -----------------------------------------------------------------------------------

TORN = b'{"type": "settle", "id": "b1", "micr'


def _torn(env, tail=TORN):
    with (env.state / "ledger.jsonl").open("ab") as handle:
        handle.write(tail)
    return len(tail)


def test_repair_drops_only_an_unterminated_final_line_and_appends_repair_line(env):
    env.build_done("b1")
    before = env.ledger_bytes()
    dropped = _torn(env)
    code, out = env.run("repair", stdin=Tty(str(dropped)))
    assert code == 0, out
    after = env.ledger_bytes()
    assert after.startswith(before) and len(after) > len(before)
    line = json.loads(after[len(before) :])
    assert line["type"] == "repair" and line["dropped_bytes"] == dropped
    assert _ledger(env).spent() == CAP


def _good_lines(env):
    return env.ledger_bytes().splitlines(keepends=True)


@pytest.mark.parametrize(
    "case", ["bad_middle", "bad_terminated_last", "headerless", "torn_header_only", "unknown_type"]
)
def test_repair_refuses_other_damage(env, case):
    header = _good_lines(env)[0]
    reserve = (
        json.dumps(
            {"type": "reserve", "id": "b1", "micro_usd": CAP, "cwd": "c", "projects_dir": "p"}
        )
        + "\n"
    ).encode()
    content = {
        "bad_middle": header + b"{broken\n" + reserve + TORN,
        "bad_terminated_last": header + b"{broken\n",
        "headerless": reserve + TORN,
        "torn_header_only": header[:30],
        "unknown_type": header + b'{"type": "bogus"}\n' + TORN,
    }[case]
    (env.state / "ledger.jsonl").write_bytes(content)
    code, out = env.run("repair", stdin=Tty(str(len(TORN)), str(len(header[:30]))))
    assert code != 0 and "ask Ramsey" in out
    assert env.ledger_bytes() == content


def test_repair_refuses_without_tty(env):
    dropped = _torn(env)
    before = env.ledger_bytes()
    code, out = env.run("repair", stdin=Tty(str(dropped), tty=False))
    assert code != 0 and "terminal" in out
    assert env.ledger_bytes() == before


def test_repair_refuses_a_mistyped_byte_count(env):
    dropped = _torn(env)
    before = env.ledger_bytes()
    code, _out = env.run("repair", stdin=Tty(str(dropped + 1)))
    assert code != 0
    assert env.ledger_bytes() == before


def test_repair_text_says_what_a_dropped_reserve_or_settle_means(env):
    dropped = _torn(env)
    code, out = env.run("repair", stdin=Tty(str(dropped)))
    assert code == 0, out
    assert "reserve" in out and "settle" in out
    assert "re-running `finish`" in out
    assert f"{dropped} bytes" in out


def test_start_after_repair_of_a_dropped_abort_settle_refuses_and_names_abort(env):
    env.clock.at(10, 0)
    assert env.start(build_id="b1")[0] == 0
    env.spend(10, 5, 300_000)
    env.clock.at(10, 30)
    assert env.abort("b1")[0] == 0
    lines = _good_lines(env)
    assert json.loads(lines[-1])["type"] == "settle"
    torn = lines[-1][:20]
    (env.state / "ledger.jsonl").write_bytes(b"".join(lines[:-1]) + torn)
    code, out = env.run("repair", stdin=Tty(str(len(torn))))
    assert code == 0, out
    env.clock.at(11, 0)
    code, out = env.start(build_id="b2")
    assert code != 0 and "build abort b1" in out
