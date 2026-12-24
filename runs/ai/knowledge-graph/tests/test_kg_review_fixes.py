"""Review round 1 fixes: IN-001 (precision record gates promote), RT-001 (page writes are
all-or-nothing), RT-002 (jev KG_LIVE + unmetered spend), SG-001 (band-rate text), SG-002
(approve needs a terminal)."""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from dataclasses import replace
from pathlib import Path

import httpx
import pytest
from kg_fakes import ScriptedProposer, ScriptedSeat
from test_kg_build import CAL, GRADER, REQUIRES, Env, good_proposer, settings_for
from test_kg_cli import Tty, argv

from kg import build as kb
from kg import cli
from kg.judge.calibration import Obs, calibrate
from kg.judge.jev import JevSeat
from kg.models import Candidate, NotRun, Usage, Verdict
from kg.profile import BuildRefused
from kg.route import BuildHalted

RUN = Path(__file__).resolve().parent.parent


def load_evals_run():  # type: ignore[no-untyped-def]
    spec = importlib.util.spec_from_file_location("kg_evals_run", RUN / "evals" / "run.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules["kg_evals_run"] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def env(tmp_path: Path, clean_env: pytest.MonkeyPatch) -> Env:
    return Env(tmp_path)


class LiveProposer(ScriptedProposer):
    live = True


def promote(env: Env, build_id: str = "b1") -> list[str]:
    return kb.promote(env.store, build_id, records_dir=env.records, decisions_dir=env.decisions)


# -- IN-001 -----------------------------------------------------------------------------


def test_live_proposer_build_does_not_promote_without_a_precision_record(env: Env) -> None:
    r = env.run(LiveProposer({"pages/normal.md": [CAL], "pages/injected.md": [GRADER]}))
    assert r.live_proposer and r.promotable
    with pytest.raises(BuildRefused, match=r"no measured accept-tier precision.*undecided"):
        promote(env)
    assert env.store.stats("b1").status == "complete"
    kb.record_accept_precision(env.decisions, "b1", checked=30, correct=28, by="ramsey")
    promote(env)
    assert env.store.stats("b1").status == "promoted"


def test_a_proposer_that_does_not_say_it_is_live_is_held_to_the_check(env: Env) -> None:
    proposer = good_proposer()

    class Undeclared:
        name = "undeclared"
        last_usage = None

        async def propose(self, page, pack):
            got = await proposer.propose(page, pack)
            self.last_usage = proposer.last_usage
            return got

    assert env.run(Undeclared()).live_proposer
    with pytest.raises(BuildRefused, match="accept-tier precision"):
        promote(env)


def test_a_report_without_the_live_field_is_held_to_the_check(env: Env) -> None:
    env.run(good_proposer())
    path = next(p for p in env.records.rglob("*.json") if "live_proposer" in p.read_text())
    data = json.loads(path.read_text())
    del data["live_proposer"]
    path.write_text(json.dumps(data))
    with pytest.raises(BuildRefused, match="accept-tier precision"):
        promote(env)


def test_precision_record_is_per_build(env: Env) -> None:
    env.run(LiveProposer(good_proposer().script), build_id="b1")
    kb.record_accept_precision(env.decisions, "other", checked=30, correct=30, by="ramsey")
    with pytest.raises(BuildRefused, match="accept-tier precision"):
        promote(env)


def test_offline_build_promotes_without_a_precision_record(env: Env) -> None:
    r = env.run(good_proposer())
    assert not r.live_proposer
    promote(env)
    assert env.store.stats("b1").status == "promoted"


def test_precision_is_computed_from_counts_and_validated(env: Env) -> None:
    rec = kb.record_accept_precision(env.decisions, "b1", checked=30, correct=27, by=" ramsey ")
    assert rec.precision == pytest.approx(0.9) and rec.by == "ramsey"
    lo, hi = rec.wilson95
    assert lo < 0.9 < hi and 0.73 < lo < 0.75 and 0.96 < hi < 0.98
    (row,) = kb.read_decisions(env.decisions, "b1")
    assert row["checked"] == 30 and row["correct"] == 27 and "precision" not in row
    for bad in (
        {"checked": 0, "correct": 0},
        {"checked": 5, "correct": 6},
        {"checked": 5, "correct": -1},
    ):
        with pytest.raises(BuildRefused):
            kb.record_accept_precision(env.decisions, "b1", by="r", **bad)
    with pytest.raises(BuildRefused, match="name the person"):
        kb.record_accept_precision(env.decisions, "b1", checked=5, correct=5, by=" ")


def test_malformed_precision_rows_do_not_count(env: Env) -> None:
    kb.append_decision(
        env.decisions, "b1", {"kind": "accept_precision", "checked": 5, "correct": 9, "by": "x"}
    )
    kb.append_decision(env.decisions, "b1", {"kind": "accept_precision", "precision": 1.0})
    assert kb.accept_precision(env.decisions, "b1") is None


def test_record_precision_cli_needs_a_terminal_and_writes_counts(
    env: Env, capsys: pytest.CaptureFixture[str]
) -> None:
    a = [*argv(env, "record-precision", "b1"), "--checked", "30", "--correct", "27", "--by", "r"]
    assert cli.main(a, stdin=object()) == cli.EXIT_REFUSED
    assert not env.decisions.exists()
    assert cli.main(a, stdin=Tty()) == 0
    assert "0.900" in capsys.readouterr().out
    assert kb.accept_precision(env.decisions, "b1").correct == 27  # type: ignore[union-attr]
    assert cli.main(argv(env, "record-precision", "b1"), stdin=Tty()) == cli.EXIT_REFUSED


# -- RT-001 -----------------------------------------------------------------------------


def test_judge_failing_on_the_nth_call_leaves_none_of_the_page_served(env: Env) -> None:
    calls = {"n": 0}

    def rule(c: Candidate, w: str) -> Verdict | NotRun | tuple[str, float]:
        calls["n"] += 1
        return NotRun(reason="http_error: boom") if calls["n"] == 2 else ("supported", 0.95)

    r = env.run(
        ScriptedProposer({"pages/normal.md": [CAL], "pages/injected.md": [GRADER, REQUIRES]}),
        ScriptedSeat(rule),
    )
    assert calls["n"] == 3 and r.judge_not_run == 1
    # normal.md is whole; injected.md's first, successful verdict was not written
    assert env.store.stats("b1").triples == {"accept": 1}
    kb.promote(
        env.store, "b1", records_dir=env.records, decisions_dir=env.decisions,
        waive=["pages/injected.md"], reason="judge outage",
    )  # fmt: skip
    assert env.store.hops({"grader"}, 1) == [] and env.store.hops({"Rubric grading"}, 1) == []


# -- RT-002 -----------------------------------------------------------------------------


def jev_args() -> argparse.Namespace:
    return argparse.Namespace(judge="jev", dry_run=False)


def test_select_seat_jev_refuses_without_kg_live_unless_a_client_is_injected(
    clean_env: pytest.MonkeyPatch,
) -> None:
    mod = load_evals_run()
    settings = replace(settings_for(), openrouter_api_key="sk-fake")
    with pytest.raises(SystemExit, match="KG_LIVE"):
        mod.select_seat(jev_args(), settings)
    client = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200)))
    assert mod.select_seat(jev_args(), settings, jev_client=client).name == "jev"
    clean_env.setenv("KG_LIVE", "1")
    assert mod.select_seat(jev_args(), settings).name == "jev"  # fake env var, nothing is called


def test_jev_usage_is_marked_unmetered_not_zero() -> None:
    settings = replace(settings_for(), openrouter_api_key="sk-fake")
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"probability": 0.8}))
    )
    import asyncio

    out = asyncio.run(JevSeat(settings, client=client).judge(GRADER, "window"))
    assert isinstance(out, Verdict) and out.usage.unmetered
    assert JevSeat.unmetered


def test_the_build_meter_halts_on_unmetered_spend_rather_than_count_it_free() -> None:
    with pytest.raises(BuildHalted, match="unmetered"):
        kb.usage_usd(Usage(model="typesafe/jev-1.13", unmetered=True))
    assert kb.usage_usd(Usage(model="scripted")) == 0.0


def test_eval_report_says_spend_is_unmetered(clean_env: pytest.MonkeyPatch) -> None:
    mod = load_evals_run()
    args = argparse.Namespace(split="test", dry_run=False, store="sqlite")
    rows = [Obs("a", "positive", "test", "supported", 0.9)]
    rep = mod.build_report(
        args, JevSeat(settings_for()), [], Path("g"), "gold", [rows], settings_for()
    )
    assert rep["spend"] == {"metered": False}
    assert any("UNMETERED" in n for n in rep["notes"])
    assert "UNMETERED" in mod.render_text(rep)


# -- SG-001 -----------------------------------------------------------------------------


def test_band_rate_threshold_text_follows_the_setting() -> None:
    mod = load_evals_run()
    obs = [Obs(f"r{i}", "positive" if i % 2 else "hard_negative", "test", "supported", i / 10)
           for i in range(10)]  # fmt: skip
    cal = calibrate({"s": [obs]})["s"]
    for halt in (0.25, 0.4):
        rows = mod.seat_metrics(cal, [obs], "test", halt)
        (band,) = [m for m in rows if m["metric"] == "review_band_rate_at_floor"]
        assert band["threshold"] == f"<= {halt:.2f} or the build halts"


def test_band_rate_threshold_defaults_to_settings(clean_env: pytest.MonkeyPatch) -> None:
    mod = load_evals_run()
    clean_env.setenv("KG_BAND_RATE_HALT", "0.3")
    obs = [Obs("r1", "positive", "test", "supported", 0.9)]
    rows = mod.seat_metrics(calibrate({"s": [obs]})["s"], [obs], "test")
    (band,) = [m for m in rows if m["metric"] == "review_band_rate_at_floor"]
    assert "0.30" in band["threshold"]


# -- SG-002 -----------------------------------------------------------------------------


def test_cli_approve_refuses_without_a_terminal(env: Env, tmp_path: Path) -> None:
    (tmp_path / "eval-v1.approval.json").unlink()
    assert cli.main([*argv(env, "approve", "eval"), "--by", "agent"], stdin=object()) == 2
    assert not (tmp_path / "eval-v1.approval.json").exists()
    assert not env.decisions.exists()


# -- review round 2 ---------------------------------------------------------------------


def test_verdicts_of_a_page_that_goes_not_run_are_not_counted_as_accepts(env: Env) -> None:
    """CR-001: the only accept is on a page that is then discarded, so the build has none."""
    r = env.run(
        ScriptedProposer({"pages/normal.md": [], "pages/injected.md": [GRADER, REQUIRES]}),
        ScriptedSeat(
            lambda c, w: ("supported", 0.95) if c == GRADER else NotRun(reason="http_error: boom")
        ),
    )
    assert env.store.stats("b1").triples == {}
    assert (r.verdicts, r.verdicts_discarded, r.judge_not_run) == (0, 1, 1)
    assert r.tiers == {"accept": 0, "review": 0, "reject": 0}
    assert r.judged_candidates == r.verdicts + r.verdicts_discarded + r.judge_not_run
    assert "1 discarded with their page" in r.render()
    ok, reasons = kb.assess(r, waived={p for p, _ in r.not_run})
    assert not ok and any("zero accepted" in why for why in reasons)


def test_an_unmetered_judge_halts_the_build(env: Env) -> None:
    """TE-001: the judge's usage reaches the meter, so spend nobody can count stops the build."""
    usage = Usage(model="typesafe/jev-1.13", unmetered=True)
    r = env.run(
        good_proposer(),
        ScriptedSeat(lambda c, w: Verdict(label="supported", score=0.95, usage=usage)),
    )
    assert r.status == "halted" and "unmetered" in (r.halted_reason or "")
    assert not r.promotable and env.store.stats("b1").triples == {}


@pytest.mark.parametrize("judge", ["claude", "jev"])
@pytest.mark.parametrize("value", ["0", "false", ""])
def test_select_seat_needs_kg_live_to_be_exactly_1(
    clean_env: pytest.MonkeyPatch, judge: str, value: str
) -> None:
    clean_env.setenv("KG_LIVE", value)
    settings = replace(settings_for(), openrouter_api_key="sk-fake")
    with pytest.raises(SystemExit, match="KG_LIVE"):
        load_evals_run().select_seat(argparse.Namespace(judge=judge, dry_run=False), settings)


def test_replacing_a_precision_record_is_visible(
    env: Env, capsys: pytest.CaptureFixture[str]
) -> None:
    env.run(LiveProposer({"pages/normal.md": [CAL], "pages/injected.md": [GRADER]}))
    base = [*argv(env, "record-precision", "b1"), "--checked", "30", "--by", "r", "--correct"]
    assert cli.main([*base, "12"], stdin=Tty()) == 0
    assert "replaces" not in capsys.readouterr().out
    assert cli.main([*base, "29"], stdin=Tty()) == 0
    assert "replaces 1 earlier record(s)" in capsys.readouterr().out
    assert cli.main(argv(env, "promote", "b1")) == 0
    assert "29/30 by r (record 2 of 2)" in capsys.readouterr().out
