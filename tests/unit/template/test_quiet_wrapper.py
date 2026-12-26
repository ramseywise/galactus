"""template/_scaffold/scripts/quiet.py: one line on success, full output on failure,
exit status preserved, VERBOSE=1 streams everything."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

TOOL = Path(__file__).resolve().parents[3] / "template" / "_scaffold" / "scripts" / "quiet.py"
NOISY = "import sys\nfor i in range(50): print(f'line {i}')\nsys.exit(%d)"


def run(code: int, verbose: bool = False) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if k != "VERBOSE"}
    if verbose:
        env["VERBOSE"] = "1"
    return subprocess.run(
        [sys.executable, str(TOOL), "demo", sys.executable, "-c", NOISY % code],
        capture_output=True,
        text=True,
        env=env,
    )


def test_success_prints_one_line() -> None:
    r = run(0)
    assert r.returncode == 0
    assert r.stdout.startswith("ok: demo")
    assert len(r.stdout.strip().splitlines()) == 1


def test_failure_prints_full_output_and_keeps_exit_status() -> None:
    r = run(3)
    assert r.returncode == 3
    assert "line 0" in r.stdout and "line 49" in r.stdout
    assert "FAILED: demo (exit 3)" in r.stdout


def test_verbose_streams_output_on_success() -> None:
    r = run(0, verbose=True)
    assert r.returncode == 0
    assert "line 49" in r.stdout
    assert "ok: demo" not in r.stdout
