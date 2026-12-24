"""Eval runner: deterministic metrics, honest not_run, hash refusal."""

import json
import subprocess
import sys

from prototyper.evalkit import run as ek
from prototyper.sections import repo_root


def test_model_dependent_metrics_are_not_run_and_never_pass(capsys):
    record = ek.build_record()
    assert set(record["model_dependent"]) == set(ek.MODEL_DEPENDENT)
    assert all(v == "not_run (reason: dry run)" for v in record["model_dependent"].values())
    table = ek.format_table(record)
    model_part = table.split("MODEL-DEPENDENT", 1)[1]
    assert "pass" not in model_part.lower()
    assert record["state"] == "dry-run (not evidence of quality)"


def test_routing_reports_all_three_counts_and_no_wrong():
    routing = ek.build_record()["deterministic"]["track_routing"]
    assert routing["wrong"] == 0
    assert routing["correct"] >= 1  # ml-churn, A8: correct, not merely not wrong
    assert routing["correct"] + routing["abstained"] + routing["wrong"] == 7
    assert routing["rule_should_route_missed"] == []
    line = next(x for x in ek.format_table(ek.build_record()).splitlines() if "routing" in x)
    assert "correct=" in line and "abstained=" in line and "wrong=" in line


def test_record_has_baseline_metrics_for_both_specs():
    specs = ek.build_record()["deterministic"]["baseline_specs"]
    assert set(specs) == set(ek.BASELINE_SPECS)
    for m in specs.values():
        assert m["components"] > 0
        assert "rate" in m["citations"] and "rate" in m["unsourced_numbers"]
    assert all(r["within_cap"] for r in ek.build_record()["deterministic"]["router_sizes"])


def test_out_file_is_valid_json_and_deterministic(tmp_path):
    a, b = tmp_path / "a.json", tmp_path / "b.json"
    assert ek.main(["--out", str(a)]) == 0
    assert ek.main(["--out", str(b)]) == 0
    assert a.read_bytes() == b.read_bytes()
    data = json.loads(a.read_text())
    assert data["hashes"] and data["deterministic"]


def test_compare_refuses_on_hash_drift_and_names_the_key(tmp_path, capsys):
    out = tmp_path / "rec.json"
    ek.main(["--out", str(out)])
    data = json.loads(out.read_text())
    key = next(k for k in data["hashes"] if k.startswith("gold/"))
    data["hashes"][key] = "0" * 64
    out.write_text(json.dumps(data))
    assert ek.main(["--compare", str(out)]) == 1
    assert key in capsys.readouterr().err
    assert ek.main(["--compare", str(out), "--allow-hash-drift"]) == 0


def test_compare_with_identical_record_exits_zero(tmp_path):
    out = tmp_path / "rec.json"
    ek.main(["--out", str(out)])
    assert ek.main(["--compare", str(out)]) == 0


def test_hashes_cover_router_wrapper_gold_and_baselines():
    keys = ek.build_record()["hashes"]
    for prefix in ("router/", "prompt_sha256/", "wrapper/", "gold/", "baseline/"):
        assert any(k.startswith(prefix) for k in keys), prefix


def test_committed_baseline_record_exists_and_is_dry_run():
    path = repo_root() / "evals" / "prototyper" / "baseline-dry-run.json"
    assert json.loads(path.read_text())["state"] == "dry-run (not evidence of quality)"
    ignored = subprocess.run(["git", "check-ignore", str(path)], cwd=repo_root())
    assert ignored.returncode == 1


def test_module_entry_point_exits_zero(tmp_path):
    root = repo_root()
    proc = subprocess.run(
        [sys.executable, "-m", "prototyper.evalkit", "--out", str(tmp_path / "o.json")],
        cwd=root,
        env={"PYTHONPATH": str(root / "src"), "PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    assert "not_run (reason: dry run)" in proc.stdout
