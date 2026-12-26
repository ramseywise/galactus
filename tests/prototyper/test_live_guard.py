"""The live ceiling (#60 step 3): 1 USD by default under PROTOTYPER_LIVE, checked before each
paid call, resolved the same way on `run` and `resume`. No network, no spend: the live port is
built with no key, so it refuses before any client exists, or is a counting fake."""

from typing import ClassVar

import pytest

from prototyper import cli as cli_mod
from prototyper.meter import Meter
from prototyper.ports import GuardedPort, ModelResult, SpendCeilingExceeded, Usage
from prototyper.runfs import RunDir
from prototyper.scripted import ScriptedModelPort
from tests.prototyper.conftest import PRD_AGENT
from tests.prototyper.graph_helpers import write_prd

LIVE = {"PROTOTYPER_LIVE": "1"}  # no key: the port refuses before any client is built
BAD = {"markdown": "# nothing", "open_questions": [], "ml_component": False}


class SpyMeter(Meter):
    made: ClassVar[list] = []

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.seed = self.spent
        SpyMeter.made.append(self)


class PricedScripted(ScriptedModelPort):
    def complete(self, **kw):
        res = super().complete(**kw)
        return ModelResult(res.parsed, Usage("claude-sonnet-5-5", 1000, 1000), res.raw)


class CountingPaid:
    name = "counting"
    is_paid = True

    def __init__(self):
        self.calls = 0

    def complete(self, **kw):
        self.calls += 1
        return ModelResult({}, Usage("claude-sonnet-5-5", 10, 10))


@pytest.fixture
def spy(monkeypatch):
    SpyMeter.made = []
    monkeypatch.setattr(cli_mod, "Meter", SpyMeter)
    return SpyMeter


@pytest.fixture
def prd(tmp_path):
    return write_prd(tmp_path, PRD_AGENT)


def _live_run(prd, run_dir, *extra):
    return cli_mod.main(["run", str(prd), "--run-dir", str(run_dir), *extra], env=LIVE)


# --- pre-call check ---


def test_tripped_meter_makes_zero_paid_calls():
    inner = CountingPaid()
    port = GuardedPort(inner, live=True, meter=Meter(1.0, spent=2.0))
    with pytest.raises(SpendCeilingExceeded):
        port.complete(node="n", system="s", user="u", schema=dict)
    assert inner.calls == 0


def test_ceiling_zero_pays_for_nothing():
    inner = CountingPaid()
    port = GuardedPort(inner, live=True, meter=Meter(0.0))
    with pytest.raises(SpendCeilingExceeded):
        port.complete(node="n", system="s", user="u", schema=dict)
    assert inner.calls == 0


def test_an_unspent_meter_still_makes_the_call():
    inner = CountingPaid()
    GuardedPort(inner, live=True, meter=Meter(1.0)).complete(
        node="n", system="s", user="u", schema=dict
    )
    assert inner.calls == 1


# --- ceiling resolution ---


def test_live_default_flags_build_a_one_dollar_meter(tmp_path, prd, spy):
    _live_run(prd, tmp_path / "r")
    assert [m.ceiling_usd for m in spy.made] == [1.0]


def test_live_ceiling_above_one_dollar_exits_2_and_creates_nothing(tmp_path, prd, spy, capsys):
    run_dir = tmp_path / "r"
    assert _live_run(prd, run_dir, "--ceiling-usd", "2") == 2
    assert "1" in capsys.readouterr().err and not run_dir.exists() and spy.made == []


def test_live_explicit_zero_is_honoured_not_replaced_by_the_default(tmp_path, prd, spy):
    _live_run(prd, tmp_path / "r", "--ceiling-usd", "0")
    assert [m.ceiling_usd for m in spy.made] == [0.0]


def test_dry_run_keeps_its_five_dollar_default_and_accepts_five(tmp_path, prd, spy):
    for extra in ((), ("--ceiling-usd", "5")):
        spy.made.clear()
        run_dir = tmp_path / f"r{len(extra)}"
        cli_mod.main(["run", str(prd), "--dry-run", "--run-dir", str(run_dir), *extra], env={})
        assert [m.ceiling_usd for m in spy.made] == [5.0]


def test_live_resume_re_resolves_one_dollar_and_seeds_from_the_ledger(tmp_path, prd, monkeypatch):
    SpyMeter.made = []
    monkeypatch.setattr(cli_mod, "Meter", SpyMeter)
    monkeypatch.setattr(cli_mod, "ScriptedModelPort", PricedScripted)
    run_dir = tmp_path / "run"
    code = cli_mod.main(
        ["run", str(prd), "--dry-run", "--run-dir", str(run_dir), "--run-id", "g"],
        env={},
        script={"draft_requirements": [BAD, BAD]},
    )
    assert code == 1
    ledger = RunDir(run_dir).spend_total()
    assert ledger > 0
    SpyMeter.made = []
    cli_mod.main(["resume", "--run-dir", str(run_dir)], env=LIVE)
    (meter,) = SpyMeter.made
    assert meter.ceiling_usd == 1.0 and meter.seed >= ledger


def test_live_resume_refuses_an_explicit_ceiling_above_one_dollar(tmp_path, spy, capsys):
    assert cli_mod.main(["resume", "--run-dir", str(tmp_path), "--ceiling-usd", "3"], env=LIVE) == 2
    assert spy.made == []
