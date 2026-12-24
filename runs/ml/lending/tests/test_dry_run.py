"""Dry-run tests — the full harness path on the synthetic twins.

Toolkit-coupled: these tests import `run.py`, whose module scope imports `ml.*`, so the
whole file skips with an explicit reason when the toolkit cannot be imported (plan Open Question 4's posture — a skip that reads as green is the hazard, so the
reason is explicit).

`run.py` is loaded by explicit file path under a private module name: the bare name
`run` belongs to fraud's tests in this suite (see `conftest.py`), and importing it here
would shadow theirs or vice versa.
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

_POC = Path(__file__).resolve().parents[1]
_SRC = _POC / "src"

TOOLKIT_SKIP_REASON = (
    "ml.workflows.classification or experiments.record is not importable — "
    "both are first-party packages at the repo root"
)


def _toolkit_available() -> bool:
    """Gate on whether the imports actually succeed, not on an env var.

    Both `ml/` and `experiments/` are first-party packages tracked at the repo root
    (git ls-files ml → 36 files; experiments/ → 10 files). ML_PACKAGE_ROOT, when set,
    adds an additional path — but its absence no longer gates the skip.
    """
    root = os.environ.get("ML_PACKAGE_ROOT")
    if root and root not in sys.path:
        sys.path.insert(0, root)
    try:
        import experiments.record  # noqa: F401
        import ml.workflows.classification  # noqa: F401
    except Exception:  # noqa: BLE001 — any import failure means "cannot test", not "crash"
        return False
    return True


requires_toolkit = pytest.mark.skipif(not _toolkit_available(), reason=TOOLKIT_SKIP_REASON)


def _load_run_module():
    """Import `src/run.py` as `lending_run` — never as the contested bare name `run`."""
    if "lending_run" in sys.modules:
        return sys.modules["lending_run"]
    spec = importlib.util.spec_from_file_location("lending_run", _SRC / "run.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules["lending_run"] = module
    spec.loader.exec_module(module)
    return module


@requires_toolkit
def test_dry_run_exits_zero_with_no_data_read(monkeypatch, capsys, tmp_path):
    """The POC demo target: `run.py --dry-run` exits 0 in a checkout with no CSV."""
    run_mod = _load_run_module()
    monkeypatch.setattr(
        sys, "argv", ["run.py", "--dry-run", "--summary-json", str(tmp_path / "s.json")]
    )
    # Point the data default somewhere that cannot exist: a dry run must never read it.
    monkeypatch.setattr(run_mod, "DEFAULT_DATA", tmp_path / "absent" / "never.csv")

    assert run_mod.main() == 0

    summary = json.loads(capsys.readouterr().out)
    assert summary["beats_baseline"] in (True, False, None)
    assert summary["models"], "dry run produced no model entries"
    names = [m["name"] for m in summary["models"]]
    assert "logistic" in names
    # The report landed in a temp dir, never on the tracked real report.
    assert str(_POC / "docs") not in summary["report"]
    assert (tmp_path / "s.json").exists()


@requires_toolkit
def test_dry_run_metrics_compare_against_synthetic_floor(monkeypatch, capsys):
    """Fixture-spec rule: synthetic prevalence is the baseline floor, never 0.4213."""
    import synthetic

    run_mod = _load_run_module()
    monkeypatch.setattr(sys, "argv", ["run.py", "--dry-run"])
    assert run_mod.main() == 0
    summary = json.loads(capsys.readouterr().out)

    logistic = next(m for m in summary["models"] if m["name"] == "logistic")
    # A learnable-but-weak synthetic frame: PR-AUC at or above the no-skill floor, and
    # nowhere near the leak regime. Bounds are structural, not a performance target.
    assert logistic["pr_auc"] >= synthetic.SYNTHETIC_PREVALENCE * 0.8
    assert logistic["roc_auc"] < 0.95


@requires_toolkit
def test_planted_twin_aborts_the_dry_run_path(tmp_path):
    """Invoking the dry-run path with the planted twin must abort via GuardError,
    naming the surviving planted column — exercised from tests, not the CLI."""
    import synthetic
    from frame import SEED, prepare_frame
    from guards import GuardError

    run_mod = _load_run_module()
    df = prepare_frame(synthetic.planted_leak_frame(SEED))
    with pytest.raises(GuardError) as exc_info:
        run_mod.run_pipeline(
            df,
            n_splits=5,
            models=run_mod.DRY_RUN_MODELS,
            report_path=tmp_path / "report.html",
            summary_json=None,
        )
    assert "post_outcome_score" in str(exc_info.value)
    # The abort happened before any artifact was written.
    assert not (tmp_path / "report.html").exists()


@requires_toolkit
def test_default_report_spelled_another_way_is_still_protected(monkeypatch, capsys):
    """SF-001: the guard compared spellings, so a `..` path reached the tracked report."""
    run_mod = _load_run_module()
    before = run_mod.DEFAULT_REPORT.read_bytes() if run_mod.DEFAULT_REPORT.exists() else None
    alias = _POC / "src" / ".." / "docs" / "report.html"
    # Nothing real is at stake if the guard regresses: the write itself is stubbed.
    monkeypatch.setattr(run_mod, "write_report", lambda result, path, title: path)
    monkeypatch.setattr(run_mod, "persist", lambda record, *, dry_run, target: target)
    monkeypatch.setattr(sys, "argv", ["run.py", "--dry-run", "--report", str(alias)])
    assert run_mod.main() == 0
    written = Path(json.loads(capsys.readouterr().out)["report"]).resolve()
    assert written != run_mod.DEFAULT_REPORT.resolve()
    after = run_mod.DEFAULT_REPORT.read_bytes() if run_mod.DEFAULT_REPORT.exists() else None
    assert after == before


@requires_toolkit
def test_script_starts_from_the_command_line(tmp_path):
    """In-process tests inherit pytest's `pythonpath`; only a subprocess proves the
    script finds the repo root by itself. Run from outside the repo for that reason."""
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "ML_PACKAGE_ROOT")}
    done = subprocess.run(
        [sys.executable, str(_SRC / "run.py"), "--dry-run", "--report", str(tmp_path / "r.html")],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    assert (tmp_path / "r.html").exists()
