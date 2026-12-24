"""`main()` end to end on the synthetic frame: record written, reproducible, contained.

Named apart from lending's `test_reproduce.py`: same-named modules collide in this suite.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

pytest.importorskip("ml.workflows.classification")

import run as fraud_run

from runs._shared.parity import INDEX_ROOT

_SCRIPT = Path(__file__).resolve().parents[1] / "src" / "run.py"


def _dry_run(monkeypatch, capsys, *extra: str) -> tuple[dict, dict]:
    monkeypatch.setattr(sys, "argv", ["run.py", "--dry-run", "--models", "logistic", *extra])
    assert fraud_run.main() == 0
    summary = json.loads(capsys.readouterr().out)
    (record_path,) = Path(summary["report"]).parent.glob("*.json")
    return summary, json.loads(record_path.read_text(encoding="utf-8"))


def test_dry_run_is_reproducible_and_leaves_the_real_outputs_alone(monkeypatch, capsys):
    index_before = sorted(INDEX_ROOT.glob("*"))
    real = fraud_run.DEFAULT_REPORT
    stamp = real.stat().st_mtime_ns if real.exists() else None

    first, record_a = _dry_run(monkeypatch, capsys)
    second, record_b = _dry_run(monkeypatch, capsys)

    assert first["beats_baseline"] in (True, False, None)
    assert record_a["data"]["frame_hash"] == record_b["data"]["frame_hash"]
    assert record_a["metrics"] == record_b["metrics"]
    assert first["report"] != second["report"]
    assert sorted(INDEX_ROOT.glob("*")) == index_before
    assert (real.stat().st_mtime_ns if real.exists() else None) == stamp


def test_script_starts_from_the_command_line(tmp_path):
    """Only a subprocess outside the repo proves the script finds the repo root itself."""
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "ML_PACKAGE_ROOT")}
    done = subprocess.run(
        [
            sys.executable,
            str(_SCRIPT),
            "--dry-run",
            "--models",
            "logistic",
            "--report",
            str(tmp_path / "r.html"),
        ],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    assert (tmp_path / "r.html").exists()
