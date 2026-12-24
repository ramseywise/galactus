import json
import os
from datetime import UTC, datetime

import pytest

from prototyper.runfs import OutsideRunDir, RunDir, default_run_dir, make_run_id, make_slug
from prototyper.trace import Tracer, decision_id, human_inputs, read_events


def test_writes_inside_succeed(tmp_path):
    rd = RunDir(tmp_path / "run")
    (tmp_path / "run").mkdir()
    rd.write_text("a/b.md", "hi")
    rd.write_json("c.json", {"k": 1})
    rd.append_line("log.txt", "one")
    rd.append_line("log.txt", "two")
    assert (tmp_path / "run/a/b.md").read_text() == "hi"
    assert json.loads((tmp_path / "run/c.json").read_text()) == {"k": 1}
    assert (tmp_path / "run/log.txt").read_text() == "one\ntwo\n"


def test_write_text_leaves_no_temp_files(tmp_path):
    rd = RunDir(tmp_path)
    rd.write_text("x.md", "1")
    rd.write_text("x.md", "2")
    assert sorted(p.name for p in tmp_path.iterdir()) == ["x.md"]
    assert (tmp_path / "x.md").read_text() == "2"


def test_dotdot_absolute_and_symlink_escapes_raise_and_leave_no_file(tmp_path):
    run = tmp_path / "run"
    run.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    rd = RunDir(run)
    with pytest.raises(OutsideRunDir):
        rd.write_text("../x", "no")
    with pytest.raises(OutsideRunDir):
        rd.write_text(str(outside / "abs.txt"), "no")
    os.symlink(outside, run / "link")
    with pytest.raises(OutsideRunDir):
        rd.write_text("link/y.txt", "no")
    with pytest.raises(OutsideRunDir):
        rd.append_line("link/y.txt", "no")
    assert not (tmp_path / "x").exists()
    assert list(outside.iterdir()) == []


def test_promote_scaffold_and_remove_stale_tmp(tmp_path):
    rd = RunDir(tmp_path)
    tmp = rd.scaffold_tmp()
    (tmp / "f.txt").write_text("x")
    final = rd.promote_scaffold()
    assert final == tmp_path.resolve() / "scaffold"
    assert (final / "f.txt").read_text() == "x"
    assert not (tmp_path / "scaffold.tmp").exists()
    rd2 = RunDir(tmp_path / "other")
    (rd2.scaffold_tmp() / "stale").write_text("s")
    rd2.remove_stale_tmp()
    assert not (tmp_path / "other" / "scaffold.tmp").exists()
    rd2.remove_stale_tmp()  # idempotent


def test_slug_run_id_and_default_dir(tmp_path):
    assert make_slug("My PRD (v2).md") == "my-prd-v2"
    assert make_slug("!!!.md") == "prd"
    assert len(make_slug("a" * 100 + ".md")) == 40
    rid = make_run_id(datetime(2026, 11, 10, 1, 2, 3, tzinfo=UTC), "abcdef0123456789")
    assert rid == "20261110T010203Z-abcdef01"
    assert default_run_dir(tmp_path, "s", rid) == tmp_path / "designs" / f"s-{rid}"


def test_trace_is_json_lines_with_event_and_ts(tmp_path):
    t = Tracer(tmp_path)
    t.start("intake_prd", loaded_sections=[])
    t.done("intake_prd", output={"a": 1})
    t.event("custom.thing", n=3)
    t.close()
    lines = (tmp_path / "trace.jsonl").read_text().splitlines()
    assert len(lines) == 3
    parsed = [json.loads(line) for line in lines]
    assert [p["event"] for p in parsed] == [
        "graph.intake_prd.start",
        "graph.intake_prd.done",
        "custom.thing",
    ]
    assert all("ts" in p for p in parsed)


def test_two_tracers_do_not_cross_write(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    ta, tb = Tracer(a), Tracer(b)
    ta.event("only.a")
    tb.event("only.b")
    ta.event("only.a2")
    assert [e["event"] for e in read_events(a / "trace.jsonl")] == ["only.a", "only.a2"]
    assert [e["event"] for e in read_events(b / "trace.jsonl")] == ["only.b"]


def test_human_inputs_counts_distinct_decision_ids(tmp_path):
    t = Tracer(tmp_path)
    d = {"decision": "approve", "feedback": ""}
    t.decision("requirements_gate", 0, d)
    t.decision("requirements_gate", 0, d)  # replay of the same event
    assert human_inputs(tmp_path / "trace.jsonl") == 1
    t.decision("requirements_gate", 1, d)  # next revision counter: a new decision
    t.decision("design_gate", 0, d)
    assert human_inputs(tmp_path / "trace.jsonl") == 3


def test_decision_id_is_stable_and_key_order_independent():
    a = decision_id("g", 1, {"x": 1, "y": 2})
    assert a == decision_id("g", 1, {"y": 2, "x": 1})
    assert a != decision_id("g", 2, {"x": 1, "y": 2})
    assert a != decision_id("h", 1, {"x": 1, "y": 2})


def test_human_inputs_missing_file_is_zero(tmp_path):
    assert human_inputs(tmp_path / "nope.jsonl") == 0


def test_human_inputs_idless_replayed_decision_counts_once(tmp_path):
    with Tracer(tmp_path) as tr:
        tr.event("graph.requirements_gate.decision", decision={"decision": "approve"})
        tr.event("graph.requirements_gate.decision", decision={"decision": "approve"})
    assert human_inputs(tmp_path / "trace.jsonl") == 1
