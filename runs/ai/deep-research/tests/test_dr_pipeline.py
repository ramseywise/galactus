"""The thin run: it loads the template's real graph and runs it offline."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
from core.research.budget import BudgetConfigError
from deep_research import cli, paths, pipeline, prices

SRC = Path(__file__).resolve().parents[1] / "src"
GOOD = {
    "claim": "Northwind revenue in 2023 was 40 million dollars",
    "source_id": "src-1",
    "quote": "Northwind revenue in 2023 was 40 million dollars.",
}


def test_pipeline_runs_the_loaded_graph_end_to_end(tmp_path):
    src = paths.CORPUS_DIR / "nw-revenue.json"
    (tmp_path / src.name).write_text(src.read_text(encoding="utf-8"), encoding="utf-8")
    state, model, budget = pipeline.run(cite=[{"claims": [GOOD]}], corpus_dir=tmp_path)
    assert paths.graph_module().__file__ == str(paths.GRAPH_FILE)
    assert [t["name"] for t in state["trace"]] == ["plan", "search", "read", "cite", "verify"]
    assert len(state["kept"]) == 1 and state["kept"][0].source_id == "src-1"
    assert model.cite_calls == 1 and 0 < budget.spent_usd < 0.05


def test_paths_inserts_template_root_without_pytest_pythonpath():
    code = (
        "import sys; sys.path.insert(0, sys.argv[1]);"
        "from deep_research import paths; import core.research.claims as c;"
        "print(c.__file__)"
    )
    out = subprocess.run(
        [sys.executable, "-I", "-c", code, str(SRC)],
        capture_output=True,
        text=True,
        env={},
        check=False,
    )
    assert out.returncode == 0, out.stderr
    assert str(paths.TEMPLATE_ROOT) in out.stdout


def test_pipeline_refuses_unpriced_model():
    with pytest.raises(BudgetConfigError):
        pipeline.run(cite=[], model="claude-unpriced-test")


def test_paths_missing_template_file_fails_clearly(tmp_path):
    with pytest.raises(paths.TemplateFileMissingError, match="not found"):
        paths.load_by_path("dr_missing_probe", tmp_path / "nope.py")


def test_prices_come_from_the_template_pricing_file():
    assert prices.price_fn.__module__ == "dr_template_pricing"
    assert paths.pricing_module().__file__ == str(paths.PRICING_FILE)
    assert prices.price_fn(prices.MODEL, 10_000, 0) == pytest.approx(0.001)
    assert prices.price_fn("claude-unpriced-test", 1, 1) is None


def test_cli_live_flag_refuses(capsys):
    assert cli.main(["--live"]) == 2
    assert "not implemented" in capsys.readouterr().err


def test_cli_offline_demo_prints_a_labelled_answer(capsys):
    assert cli.main([]) == 0
    out = capsys.readouterr().out
    assert "Quoted from these sources" in out and "verified" not in out
