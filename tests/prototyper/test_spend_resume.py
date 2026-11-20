"""A12 through the CLI: spend is durable per charge, and a resumed meter starts at the true total.

Scripted ports only. The "priced" port reports sonnet-sized usage on every call so the meter
moves; no network, no paid call.
"""

import argparse
from typing import ClassVar

import pytest

from prototyper import cli as cli_mod
from prototyper.graph import checkpoint_state, open_checkpointer
from prototyper.meter import Meter
from prototyper.ports import GuardedPort, LiveCallBlocked, ModelResult, Usage
from prototyper.runfs import RunDir
from prototyper.scripted import ScriptedModelPort
from tests.prototyper.conftest import PRD_AGENT
from tests.prototyper.graph_helpers import write_prd

RUN_ID = "spend"
CALL_COST = 1000 * 2.0 / 1e6 + 1000 * 10.0 / 1e6  # one priced call
BAD = {"markdown": "# nothing", "open_questions": [], "ml_component": False}


class PricedScripted(ScriptedModelPort):
    def complete(self, **kw):
        res = super().complete(**kw)
        return ModelResult(res.parsed, Usage("claude-sonnet-5-5", 1000, 1000), res.raw)


class SpyMeter(Meter):
    made: ClassVar[list] = []

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.seed = self.spent
        SpyMeter.made.append(self)


@pytest.fixture
def priced(monkeypatch):
    SpyMeter.made = []
    monkeypatch.setattr(cli_mod, "ScriptedModelPort", PricedScripted)
    monkeypatch.setattr(cli_mod, "Meter", SpyMeter)


@pytest.fixture
def failed_run(tmp_path, priced):
    """A run whose draft_requirements raised after two paid calls."""
    prd = write_prd(tmp_path, PRD_AGENT)
    run_dir = tmp_path / "run"
    code = cli_mod.main(
        ["run", str(prd), "--dry-run", "--run-dir", str(run_dir), "--run-id", RUN_ID],
        env={},
        script={"draft_requirements": [BAD, BAD]},
    )
    assert code == 1
    return run_dir


def _checkpoint_spent(run_dir):
    with open_checkpointer(run_dir) as saver:
        return checkpoint_state(saver, RUN_ID).get("spent_usd", 0.0)


def test_a_node_that_raises_after_paid_calls_still_leaves_them_in_the_ledger(failed_run):
    ledger = RunDir(failed_run).spend_total()
    assert ledger >= 2 * CALL_COST
    assert _checkpoint_spent(failed_run) < ledger  # the checkpoint alone undercounts


def test_resume_seeds_its_meter_from_the_true_total(failed_run):
    ledger = RunDir(failed_run).spend_total()
    ckpt = _checkpoint_spent(failed_run)
    SpyMeter.made.clear()
    code = cli_mod.main(["resume", "--run-dir", str(failed_run), "--dry-run"], env={})
    assert code == 10  # on to gate 1 with a good draft
    (meter,) = SpyMeter.made
    assert meter.seed == pytest.approx(ledger)  # fails if the seeding is removed
    assert meter.seed > ckpt
    assert RunDir(failed_run).spend_total() > ledger  # resumed charges keep landing


def test_resume_trips_the_ceiling_when_the_ledger_is_already_at_it(failed_run, capsys):
    rd = RunDir(failed_run)
    before = rd.spend_total()
    code = cli_mod.main(
        ["resume", "--run-dir", str(failed_run), "--dry-run", "--ceiling-usd", repr(before)],
        env={},
    )
    assert code == 1
    assert "spend ceiling exceeded" in capsys.readouterr().err
    assert rd.spend_total() == pytest.approx(before + CALL_COST)  # one call, then stopped


def test_a_torn_ledger_line_is_ignored(tmp_path):
    rd = RunDir(tmp_path)
    rd.record_spend(0.5)
    with open(tmp_path / "spend.ledger", "a") as fh:
        fh.write("0.2x")  # a write torn by a kill
    assert rd.spend_total() == pytest.approx(0.5)


def test_a_charge_appended_after_a_torn_tail_is_kept(tmp_path):  # RT-001 / SG-001
    rd = RunDir(tmp_path)
    rd.record_spend(0.5)
    with open(tmp_path / "spend.ledger", "a") as fh:
        fh.write("0.2")  # torn, no newline
    rd.record_spend(0.7)
    assert rd.spend_total() == pytest.approx(1.2)


def test_a_truncated_number_is_not_counted_as_a_smaller_charge(tmp_path):
    rd = RunDir(tmp_path)
    rd.record_spend(0.5)
    with open(tmp_path / "spend.ledger", "a") as fh:
        fh.write("0.12")  # '0.123456;' cut short
    assert rd.spend_total() == pytest.approx(0.5)
    rd.record_spend(0.25)  # the fragment is now its own line, still not a charge
    assert rd.spend_total() == pytest.approx(0.75)


def test_resume_with_no_ledger_seeds_from_the_checkpoint(failed_run):  # TE-001
    ckpt = _checkpoint_spent(failed_run)
    assert ckpt > 0
    (failed_run / "spend.ledger").unlink()
    SpyMeter.made.clear()
    cli_mod.main(["resume", "--run-dir", str(failed_run), "--dry-run"], env={})
    (meter,) = SpyMeter.made
    assert meter.seed == pytest.approx(ckpt)  # fails if the checkpoint term is dropped


# --- SG-001: the paid port needs PROTOTYPER_LIVE where it is built ------------------------


def test_building_a_paid_port_without_the_flag_fails_with_no_guard_in_front():
    with pytest.raises(LiveCallBlocked):
        cli_mod._build_port(False, Meter(1.0), None, {})
    with pytest.raises(LiveCallBlocked):
        cli_mod._build_port(False, Meter(1.0), None, {"PROTOTYPER_LIVE": "0"})


def test_building_a_paid_port_with_the_flag_gives_the_guarded_stub():
    port = cli_mod._build_port(False, Meter(1.0), None, {"PROTOTYPER_LIVE": "1"})
    assert isinstance(port, GuardedPort) and port.is_paid


def test_cmd_run_called_directly_without_the_flag_is_blocked(tmp_path):
    prd = write_prd(tmp_path, PRD_AGENT)
    args = argparse.Namespace(
        prd=str(prd), run_dir=str(tmp_path / "r"), run_id="x", dry_run=False, ceiling_usd=1.0
    )
    with pytest.raises(LiveCallBlocked):
        cli_mod.cmd_run(args, {}, None)  # _guard bypassed


def test_cmd_resume_called_directly_without_the_flag_is_blocked(failed_run):
    args = argparse.Namespace(
        run_dir=str(failed_run), decision=None, decision_file=None, dry_run=False, ceiling_usd=1.0
    )
    with pytest.raises(LiveCallBlocked):
        cli_mod.cmd_resume(args, {}, None)
