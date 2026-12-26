"""The partitioned pipeline runner: steps, lineage, idempotency, backfill, drift step, CLI."""

from __future__ import annotations

import ast
import json
import shutil
import subprocess
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

import ml
from ml.api import ScoringService
from ml.api.batch import fingerprint_frame, score_partition
from ml.ingest.contract import infer_contract
from ml.persistence import ModelMetadata, save_model
from ml.pipeline import (
    PartitionLockedError,
    PartitionTooSmallError,
    Step,
    StepResult,
    backfill,
    refused,
    run_partition,
)
from ml.pipeline.__main__ import main
from ml.pipeline.core import code_version, tree_sha256, validate_partition, validate_steps
from ml.pipeline.lineage import sha256_file
from ml.pipeline.standard import PipelineConfig, standard_steps

P = "2026-12-25"
PIPELINE_DIR = Path(ml.__file__).parent / "pipeline"
SCAFFOLD = Path(ml.__file__).parent.parent
CV = {"git_sha": None, "dirty": None, "tree_sha256": "t"}


@pytest.fixture
def train() -> pd.DataFrame:
    rng = np.random.default_rng(0)
    return pd.DataFrame({"a": rng.normal(size=300), "b": rng.integers(0, 5, size=300)})


def _fit(train, tmp_path=None, name="m"):
    y = (train["a"] > 0).astype(int)
    pipe = make_pipeline(StandardScaler(), LogisticRegression()).fit(train, y)
    meta = ModelMetadata(
        feature_names=["a", "b"],
        model_name=name,
        trained_at="t",
        contract=infer_contract(train).model_dump(mode="json"),
    )
    if tmp_path is not None:
        return save_model(pipe, tmp_path / f"{name}.joblib", metadata=meta)
    meta.model_sha256 = "0123456789abcdef"
    return ScoringService(pipe, meta)


@pytest.fixture
def service(train) -> ScoringService:
    return _fit(train)


def _frame(n: int = 40, shift: float = 0.0, prefix: str = "r") -> pd.DataFrame:
    return pd.DataFrame(
        {
            "id": [f"{prefix}{i}" for i in range(n)],
            "a": np.linspace(-1, 1, n) + shift,
            "b": np.arange(n) % 5,
            "note": ["x"] * n,
        }
    )


def _reference(n: int = 300) -> pd.DataFrame:
    rng = np.random.default_rng(5)
    return pd.DataFrame(
        {
            "id": [f"ref{i}" for i in range(n)],
            "a": rng.normal(size=n),
            "b": rng.integers(0, 5, size=n),
            "note": ["x"] * n,
        }
    )


def _config(service, frames, reference=None, **kw):
    base = {
        "service": service,
        "input_loader": lambda p: frames[p].copy(),
        "id_column": "id",
        "passthrough": ["note"],
        "min_partition_rows": 10,
        "reference_path": reference,
    }
    base.update(kw)
    return PipelineConfig(**base)


@pytest.fixture
def ref_path(tmp_path) -> Path:
    path = tmp_path / "reference.csv"
    _reference().to_csv(path, index=False)
    return path


# --- Step 1: core ---------------------------------------------------------------------


@pytest.mark.parametrize("good", ["2026-12-25", "2024-02-29"])
def test_partition_accepts_iso_dates(good):
    assert validate_partition(good) == good


@pytest.mark.parametrize("bad", ["20261225", "2026-2-5", "../x", "2026-13-01", "", "2026-12-25 "])
def test_partition_rejects_everything_else(bad):
    with pytest.raises(ValueError):
        validate_partition(bad)


def _noop(partition, ctx):
    return StepResult(status="ok")


def test_step_input_from_a_later_step_is_rejected():
    steps = [
        Step("a", _noop, inputs=("out/b.txt",), outputs=("out/a.txt",)),
        Step("b", _noop, outputs=("out/b.txt",)),
    ]
    with pytest.raises(ValueError, match="not produced by an earlier step"):
        validate_steps(steps)


def test_step_with_an_unknown_source_is_rejected():
    with pytest.raises(ValueError, match="unknown source"):
        validate_steps([Step("a", _noop, inputs=("source:nope",))])


def test_two_steps_may_not_share_an_output_file_name():
    steps = [Step("a", _noop, outputs=("x/f.txt",)), Step("b", _noop, outputs=("y/f.txt",))]
    with pytest.raises(ValueError, match="file named"):
        validate_steps(steps)


def test_code_version_changes_when_source_changes(tmp_path):
    root = tmp_path / "ml"
    shutil.copytree(PIPELINE_DIR.parent, root, ignore=shutil.ignore_patterns("__pycache__"))
    before = tree_sha256(root)
    (root / "pipeline" / "core.py").write_text("# edited\n", encoding="utf-8")
    assert tree_sha256(root) != before
    assert code_version(root)["tree_sha256"]


def test_pipeline_package_imports_nothing_from_experiments_and_never_reads_the_clock():
    for path in PIPELINE_DIR.glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                assert node.module.split(".")[0] != "experiments", path.name
            if isinstance(node, ast.Import):
                assert all(a.name.split(".")[0] != "experiments" for a in node.names), path.name
            if isinstance(node, ast.Attribute):
                assert node.attr not in {"today", "now", "utcnow"}, f"{path.name}: {node.attr}"


# --- Step 2: lineage --------------------------------------------------------------------


def _toy_steps(fail_second=False, payload="v1"):
    def first(partition, ctx):
        (ctx.out_dir / "t").mkdir(parents=True, exist_ok=True)
        (ctx.out_dir / "t" / f"{partition}.txt").write_text(payload)
        return StepResult(status="ok", input_fingerprints={"source:frame": "fp1"})

    def second(partition, ctx):
        if fail_second:
            raise RuntimeError("boom")
        (ctx.out_dir / "u").mkdir(parents=True, exist_ok=True)
        (ctx.out_dir / "u" / f"{partition}.csv").write_text("x")
        return StepResult(status="ok")

    return [
        Step("one", first, inputs=("source:frame",), outputs=("t/{partition}.txt",)),
        Step("two", second, inputs=("t/{partition}.txt",), outputs=("u/{partition}.csv",)),
    ]


def _lineage(out, step="one"):
    return json.loads((out / "lineage" / P / f"{step}.json").read_text())


def test_lineage_deterministic_block_survives_a_rerun_but_run_id_differs(tmp_path):
    steps = _toy_steps()
    run_partition(steps, P, out_dir=tmp_path, code_version=CV)
    first = _lineage(tmp_path)
    run_partition(steps, P, out_dir=tmp_path, code_version=CV)
    second = _lineage(tmp_path)
    dump = lambda r: json.dumps(r["deterministic"], sort_keys=True)  # noqa: E731
    assert dump(first) == dump(second)
    assert first["run"]["run_id"] != second["run"]["run_id"]
    assert first["deterministic"]["outputs"][f"t/{P}.txt"] == sha256_file(
        tmp_path / "t" / f"{P}.txt"
    )


def test_lineage_changes_when_an_input_fingerprint_changes(tmp_path):
    def step_with(fp):
        def fn(partition, ctx):
            (ctx.out_dir / "o.txt").write_text("same")
            return StepResult(status="ok", input_fingerprints={"source:frame": fp})

        return Step("s", fn, inputs=("source:frame",), outputs=("o.txt",))

    run_partition([step_with("a")], P, out_dir=tmp_path, code_version=CV)
    a = json.dumps(_lineage(tmp_path, "s")["deterministic"], sort_keys=True)
    run_partition([step_with("b")], P, out_dir=tmp_path, code_version=CV)
    b = json.dumps(_lineage(tmp_path, "s")["deterministic"], sort_keys=True)
    assert a != b


def test_a_recorded_input_that_was_not_declared_fails_the_step(tmp_path):
    def fn(partition, ctx):
        (ctx.out_dir / "o.txt").write_text("x")
        return StepResult(status="ok", input_fingerprints={"source:frame": "a"})

    record = run_partition(
        [Step("s", fn, outputs=("o.txt",))], P, out_dir=tmp_path, code_version=CV
    )
    assert record.status == "failed"


def test_a_declared_output_that_was_not_written_fails_the_step(tmp_path):
    record = run_partition(
        [Step("s", _noop, outputs=("never.txt",))], P, out_dir=tmp_path, code_version=CV
    )
    assert record.status == "failed"


# --- Step 3: runner and backfill --------------------------------------------------------


def test_rerun_leaves_the_same_bytes_and_replaces_run_json(tmp_path):
    steps = _toy_steps()
    first = run_partition(steps, P, out_dir=tmp_path, code_version=CV)
    out = tmp_path / "t" / f"{P}.txt"
    before = out.read_bytes()
    second = run_partition(steps, P, out_dir=tmp_path, code_version=CV)
    assert out.read_bytes() == before
    run = json.loads((tmp_path / "runs" / P / "_run.json").read_text())
    assert run["run_id"] == second.run_id != first.run_id
    assert run["status"] == "ok"


def test_failing_second_step_leaves_first_output_and_marks_the_rest_not_run(tmp_path):
    steps3 = [*_toy_steps(fail_second=True), Step("three", _noop)]
    record = run_partition(steps3, P, out_dir=tmp_path, code_version=CV)
    assert (tmp_path / "t" / f"{P}.txt").read_text() == "v1"
    assert [s["status"] for s in record.steps] == ["ok", "failed", "not_run"]
    assert "boom" in record.steps[1]["reason"]
    assert _lineage(tmp_path, "two")["status"] == "failed"
    assert _lineage(tmp_path, "three")["stale_since_run_id"] == record.run_id


def test_a_failing_mark_stale_is_surfaced_in_the_run_record(tmp_path, monkeypatch):
    import ml.pipeline.runner as runner

    def broken(*_a, **_k):
        raise OSError("disk full")

    monkeypatch.setattr(runner, "mark_stale", broken)
    steps3 = [*_toy_steps(fail_second=True), Step("three", _noop)]
    record = run_partition(steps3, P, out_dir=tmp_path, code_version=CV)
    assert record.status == "failed"
    assert "could not mark three stale" in record.error
    assert "disk full" in record.error


def test_failed_run_says_failed_even_when_stale_outputs_exist(tmp_path):
    run_partition(_toy_steps(), P, out_dir=tmp_path, code_version=CV)
    run_partition(_toy_steps(fail_second=True), P, out_dir=tmp_path, code_version=CV)
    assert (tmp_path / "u" / f"{P}.csv").exists()
    assert json.loads((tmp_path / "runs" / P / "_run.json").read_text())["status"] == "failed"


def test_a_killed_run_leaves_running_not_ok(tmp_path):
    code = (
        "import os, sys\n"
        "from ml.pipeline import Step, StepResult, run_partition\n"
        "def die(p, ctx):\n    os._exit(1)\n"
        f"run_partition([Step('die', die)], {P!r}, out_dir={str(tmp_path)!r}, "
        "code_version={'git_sha': None, 'dirty': None, 'tree_sha256': 't'})\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", code],
        env={"PYTHONPATH": str(SCAFFOLD), "PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
    )
    assert done.returncode == 1
    assert json.loads((tmp_path / "runs" / P / "_run.json").read_text())["status"] == "running"


def test_two_reruns_with_different_content_both_stay_in_history(tmp_path):
    a = run_partition(_toy_steps(payload="one"), P, out_dir=tmp_path, code_version=CV)
    b = run_partition(_toy_steps(payload="two"), P, out_dir=tmp_path, code_version=CV)
    hist = tmp_path / "history" / P
    assert (hist / a.run_id / f"{P}.txt").read_text() == "one"
    assert (hist / b.run_id / f"{P}.txt").read_text() == "two"
    assert (hist / b.run_id / "lineage" / "one.json").is_file()


def test_failed_runs_are_not_snapshotted(tmp_path):
    record = run_partition(_toy_steps(fail_second=True), P, out_dir=tmp_path, code_version=CV)
    assert not (tmp_path / "history" / P / record.run_id).exists()


def test_a_locked_partition_fails_at_once_and_keeps_its_run_json(tmp_path):
    lock = tmp_path / "runs" / P / ".lock"
    lock.parent.mkdir(parents=True)
    lock.write_text("")
    with pytest.raises(PartitionLockedError):
        run_partition(_toy_steps(), P, out_dir=tmp_path, code_version=CV)
    assert lock.exists()  # not ours to remove
    assert not (tmp_path / "runs" / P / "_run.json").exists()


def test_the_lock_is_released_after_a_run(tmp_path):
    run_partition(_toy_steps(fail_second=True), P, out_dir=tmp_path, code_version=CV)
    assert not (tmp_path / "runs" / P / ".lock").exists()


def test_backfill_continues_past_a_failed_partition_and_records_it(tmp_path):
    def fn(partition, ctx):
        if partition == "2026-12-02":
            raise RuntimeError("bad day")
        (ctx.out_dir / f"{partition}.txt").write_text(partition)
        return StepResult(status="ok")

    steps = [Step("s", fn, outputs=("{partition}.txt",))]
    records = backfill(steps, "2026-12-01", "2026-12-03", out_dir=tmp_path, code_version=CV)
    assert [r.partition for r in records] == ["2026-12-01", "2026-12-02", "2026-12-03"]
    assert refused(records) == ["2026-12-02"]
    assert (tmp_path / "2026-12-03.txt").exists()
    failed = tmp_path / "runs" / "_backfill" / "2026-12-01_2026-12-03.failed"
    assert failed.read_text() == "2026-12-02\n"


def test_backfill_start_after_end_raises(tmp_path):
    with pytest.raises(ValueError):
        backfill(_toy_steps(), "2026-12-03", "2026-12-01", out_dir=tmp_path)


def test_backfill_reports_a_locked_partition_as_failed(tmp_path):
    lock = tmp_path / "runs" / "2026-12-01" / ".lock"
    lock.parent.mkdir(parents=True)
    lock.write_text("")
    records = backfill(_toy_steps(), "2026-12-01", "2026-12-01", out_dir=tmp_path, code_version=CV)
    assert records[0].status == "locked"
    assert refused(records) == ["2026-12-01"]


# --- Step 4: standard steps -------------------------------------------------------------


def test_score_step_equals_a_direct_score_partition_call(service, tmp_path):
    frames = {P: _frame()}
    run = run_partition(standard_steps(_config(service, frames)), P, out_dir=tmp_path / "a")
    score_partition(
        frames[P],
        service=service,
        out_dir=tmp_path / "b",
        partition=P,
        id_column="id",
        passthrough=["note"],
    )
    rel = Path("scores") / P / "scores.csv"
    assert (tmp_path / "a" / rel).read_bytes() == (tmp_path / "b" / rel).read_bytes()
    assert run.status == "ok_with_skips"
    lineage = _lineage(tmp_path / "a", "score")
    assert lineage["deterministic"]["inputs"]["source:frame"] == fingerprint_frame(frames[P])
    assert lineage["deterministic"]["model_version"] == service.metadata.version


def test_partition_below_the_floor_fails_before_scoring(service, tmp_path):
    frames = {P: _frame(5)}
    cfg = _config(service, frames, min_partition_rows=30)
    record = run_partition(standard_steps(cfg), P, out_dir=tmp_path)
    assert record.status == "failed"
    assert PartitionTooSmallError.__name__ in record.steps[0]["reason"]
    assert not (tmp_path / "scores" / P).exists()


def test_a_missing_ready_marker_fails_the_partition(service, tmp_path):
    cfg = _config(service, {P: _frame()}, ready_marker=str(tmp_path / "{partition}._SUCCESS"))
    assert run_partition(standard_steps(cfg), P, out_dir=tmp_path / "o").status == "failed"
    (tmp_path / f"{P}._SUCCESS").write_text("")
    assert run_partition(standard_steps(cfg), P, out_dir=tmp_path / "o").status != "failed"


def test_no_reference_is_an_explicit_skip_not_a_pass(service, tmp_path):
    record = run_partition(standard_steps(_config(service, {P: _frame()})), P, out_dir=tmp_path)
    assert record.status == "ok_with_skips"
    assert [s["status"] for s in record.steps] == ["ok", "skipped"]
    drift = json.loads((tmp_path / "monitors" / P / "drift.json").read_text())
    assert drift["status"] == "skipped" and drift["retrain_recommended"] is None


def test_a_requested_reference_that_is_missing_fails_the_step(service, tmp_path):
    cfg = _config(service, {P: _frame()}, reference=tmp_path / "nope.csv")
    record = run_partition(standard_steps(cfg), P, out_dir=tmp_path / "o")
    assert record.status == "failed" and record.steps[1]["status"] == "failed"


def test_a_shifted_partition_recommends_retrain_and_the_run_is_ok(service, ref_path, tmp_path):
    frames = {P: _frame(300, shift=4.0)}
    record = run_partition(standard_steps(_config(service, frames, ref_path)), P, out_dir=tmp_path)
    assert record.status == "ok"
    drift = json.loads((tmp_path / "monitors" / P / "drift.json").read_text())
    assert drift["status"] == "computed"
    assert drift["retrain_recommended"] is True
    assert drift["low_power"] is False
    assert drift["prediction_drift"] is not None


def test_a_small_partition_computes_but_is_low_power(service, ref_path, tmp_path):
    frames = {P: _frame(100, shift=4.0)}
    run_partition(standard_steps(_config(service, frames, ref_path)), P, out_dir=tmp_path)
    drift = json.loads((tmp_path / "monitors" / P / "drift.json").read_text())
    assert drift["low_power"] is True and drift["retrain_recommended"] is None
    assert drift["features"]


def test_a_dropped_feature_column_is_named_and_fails(service, ref_path, tmp_path):
    cfg = _config(service, {P: _frame()}, ref_path)
    score, drift = standard_steps(cfg)
    assert run_partition([score], P, out_dir=tmp_path).status == "ok"
    # scoring would already refuse a frame without column b, so run drift alone on one
    cfg.input_loader = lambda p: _frame().drop(columns=["b"])
    alone = Step(drift.name, drift.fn, ("source:frame", "source:reference"), drift.outputs)
    # the drift step also reads scores.csv, which the first run left in place
    record = run_partition([alone], P, out_dir=tmp_path)
    assert record.status == "failed"
    body = json.loads((tmp_path / "monitors" / P / "drift.json").read_text())
    assert "b" in body["missing_features"] and body["status"] == "failed"


def test_reference_sharing_ids_with_the_partition_fails(service, tmp_path):
    ref = tmp_path / "ref.csv"
    pd.concat([_reference(), _frame(3)]).to_csv(ref, index=False)
    record = run_partition(
        standard_steps(_config(service, {P: _frame()}, ref)), P, out_dir=tmp_path / "o"
    )
    assert record.status == "failed"
    assert "share" in record.steps[1]["reason"]


def test_reference_identical_to_the_partition_fails(service, tmp_path):
    frame = _frame(300, prefix="z")
    ref = tmp_path / "ref.csv"
    frame.assign(id=[f"q{i}" for i in range(300)]).to_csv(ref, index=False)
    record = run_partition(
        standard_steps(_config(service, {P: frame}, ref)), P, out_dir=tmp_path / "o"
    )
    assert record.status == "failed"
    assert "partition under test" in record.steps[1]["reason"]


def test_an_all_null_feature_on_one_side_fails_naming_it(service, ref_path, tmp_path):
    ref = _reference()
    ref["b"] = np.nan
    path = tmp_path / "ref_null.csv"
    ref.to_csv(path, index=False)
    record = run_partition(
        standard_steps(_config(service, {P: _frame()}, path)), P, out_dir=tmp_path / "o"
    )
    assert record.status == "failed" and "'b'" in record.steps[1]["reason"]


def test_drift_json_is_byte_equal_on_rerun_and_tracks_the_reference(service, ref_path, tmp_path):
    steps = standard_steps(_config(service, {P: _frame(300, shift=1.0)}, ref_path))
    run_partition(steps, P, out_dir=tmp_path, code_version=CV)
    drift = tmp_path / "monitors" / P / "drift.json"
    first = drift.read_bytes()
    det = json.dumps(_lineage(tmp_path, "drift")["deterministic"], sort_keys=True)
    run_partition(steps, P, out_dir=tmp_path, code_version=CV)
    assert drift.read_bytes() == first
    assert json.dumps(_lineage(tmp_path, "drift")["deterministic"], sort_keys=True) == det
    other = tmp_path / "ref2.csv"
    _reference(250).to_csv(other, index=False)
    run_partition(
        standard_steps(_config(service, {P: _frame(300, shift=1.0)}, other)),
        P,
        out_dir=tmp_path,
        code_version=CV,
    )
    assert json.dumps(_lineage(tmp_path, "drift")["deterministic"], sort_keys=True) != det


def test_the_14_batch_behaviour_is_unchanged_by_wrapping(service, tmp_path):
    record = run_partition(standard_steps(_config(service, {P: _frame()})), P, out_dir=tmp_path)
    status = json.loads((tmp_path / "scores" / P / "_status.json").read_text())
    assert status["status"] == "scored" and record.steps[0]["status"] == "ok"


# --- Step 5: CLI ------------------------------------------------------------------------


@pytest.fixture
def cli(train, tmp_path):
    model = _fit(train, tmp_path)
    data = tmp_path / "data"
    data.mkdir()
    for day in ("2026-12-01", "2026-12-03"):
        _frame().to_csv(data / f"{day}.csv", index=False)
    _reference().to_csv(tmp_path / "ref.csv", index=False)
    out = tmp_path / "out"
    common = [
        "--model",
        str(model),
        "--input",
        str(data / "{partition}.csv"),
        "--out",
        str(out),
        "--id-column",
        "id",
        "--passthrough",
        "note",
        "--min-rows",
        "10",
    ]
    return common, out, tmp_path


def test_cli_run_returns_zero_and_writes_the_tree(cli):
    common, out, tmp = cli
    code = main(["run", "--date", "2026-12-01", *common, "--reference", str(tmp / "ref.csv")])
    assert code == 0
    for rel in (
        "scores/2026-12-01/scores.csv",
        "monitors/2026-12-01/drift.json",
        "lineage/2026-12-01/score.json",
        "runs/2026-12-01/_run.json",
    ):
        assert (out / rel).is_file()


def test_cli_no_reference_exits_zero_and_prints_the_skip(cli, capsys):
    common, _, _ = cli
    assert main(["run", "--date", "2026-12-01", *common, "--no-reference"]) == 0
    assert "skipped steps: 1" in capsys.readouterr().out


def test_cli_requires_a_reference_decision_and_a_floor(cli):
    common, _, _ = cli
    assert main(["run", "--date", "2026-12-01", *common]) == 2
    without_floor = [
        a for i, a in enumerate(common) if a != "--min-rows" and common[i - 1] != "--min-rows"
    ]
    assert main(["run", "--date", "2026-12-01", *without_floor, "--no-reference"]) == 2


def test_cli_backfill_with_a_missing_input_exits_3_and_scores_the_rest(cli):
    common, out, tmp = cli
    code = main(
        ["backfill", "--start", "2026-12-01", "--end", "2026-12-03", *common, "--no-reference"]
    )
    assert code == 3
    assert (out / "scores/2026-12-03/scores.csv").is_file()
    failed = out / "runs/_backfill/2026-12-01_2026-12-03.failed"
    assert failed.read_text() == "2026-12-02\n"
    # make the missing day available, rerun just the failed one
    _frame().to_csv(tmp / "data" / "2026-12-02.csv", index=False)
    assert main(["backfill", "--dates-file", str(failed), *common, "--no-reference"]) == 0


@pytest.mark.parametrize("date", ["20261225", "tomorrow", "../x"])
def test_cli_bad_date_is_a_code_not_a_traceback(cli, date, capsys):
    common, _, _ = cli
    assert main(["run", "--date", date, *common, "--no-reference"]) == 2
    assert "Traceback" not in capsys.readouterr().err


def test_cli_missing_model_and_missing_template_placeholder_exit_2(cli):
    common, _, _ = cli
    bad_model = list(common)
    bad_model[bad_model.index("--model") + 1] = "/nonexistent/model.joblib"
    assert main(["run", "--date", "2026-12-01", *bad_model, "--no-reference"]) == 2
    bad_input = list(common)
    bad_input[bad_input.index("--input") + 1] = "data/fixed.csv"
    assert main(["run", "--date", "2026-12-01", *bad_input, "--no-reference"]) == 2


def test_cli_locked_partition_exits_4(cli):
    common, out, _ = cli
    lock = out / "runs" / "2026-12-01" / ".lock"
    lock.parent.mkdir(parents=True)
    lock.write_text("")
    assert main(["run", "--date", "2026-12-01", *common, "--no-reference"]) == 4


def test_cli_end_to_end_in_a_subprocess_with_a_clean_environment(cli):
    common, out, _ = cli
    done = subprocess.run(
        [
            sys.executable,
            "-m",
            "ml.pipeline",
            "run",
            "--date",
            "2026-12-01",
            *common,
            "--no-reference",
        ],
        env={"PATH": "/usr/bin:/bin", "PYTHONPATH": str(SCAFFOLD)},
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0, done.stderr
    run = json.loads((out / "runs/2026-12-01/_run.json").read_text())
    assert run["status"] == "ok_with_skips"
