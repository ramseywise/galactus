"""A non-finite ceiling or ledger value must not switch the spend ceiling off.

NaN compares false against everything, so `spent > nan` and `nan > ceiling` are
both False: before the fix, `--ceiling-usd nan` or one `nan;` ledger line meant
the meter never tripped.
"""

import argparse

import pytest

from prototyper import cli as cli_mod
from prototyper.meter import Meter
from prototyper.ports import SpendCeilingExceeded, Usage
from prototyper.runfs import SPEND_LEDGER, RunDir


@pytest.mark.parametrize("text", ["nan", "NaN", "inf", "-inf", "-1", "abc"])
def test_ceiling_flag_refuses_non_finite_or_negative(text):
    with pytest.raises(argparse.ArgumentTypeError):
        cli_mod._ceiling_usd(text)


def test_ceiling_flag_rejected_by_parser(capsys):
    with pytest.raises(SystemExit):
        cli_mod.build_parser().parse_args(["run", "prd.md", "--ceiling-usd", "nan"])
    assert "--ceiling-usd" in capsys.readouterr().err


def test_ceiling_flag_accepts_finite_amounts():
    assert cli_mod._ceiling_usd("0") == 0.0
    assert cli_mod._ceiling_usd("2.5") == 2.5


def test_meter_trips_on_nan_spent_or_ceiling():
    assert Meter(float("nan"))._tripped
    assert Meter(1.0, spent=float("nan"))._tripped


def test_meter_already_tripped_raises_on_next_charge():
    with pytest.raises(SpendCeilingExceeded):
        Meter(1.0, spent=float("nan")).charge(Usage(model="claude-sonnet-5"))


def test_ledger_skips_non_finite_and_negative_records(tmp_path):
    rd = RunDir(tmp_path)
    rd.record_spend(0.25)
    (tmp_path / SPEND_LEDGER).write_text(
        (tmp_path / SPEND_LEDGER).read_text() + "nan;\ninf;\n-5.0;\n0.5;\n",
        encoding="utf-8",
    )
    assert rd.spend_total() == pytest.approx(0.75)
