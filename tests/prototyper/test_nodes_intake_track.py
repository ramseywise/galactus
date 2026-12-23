import hashlib
from pathlib import Path

import pytest

from prototyper.nodes import NodeFailed, read_prd
from prototyper.nodes.intake import IntakeError, intake_prd
from prototyper.nodes.track import route_track
from prototyper.state import SET_BY_CLI, WRITERS
from review.signals import TrackSignals, track_signals


def _state(tmp_path, text=None, raw=None, name="prd.md"):
    p = tmp_path / name
    if raw is not None:
        p.write_bytes(raw)
    elif text is not None:
        p.write_text(text, encoding="utf-8")
    return {"prd_path": str(p), "run_id": "r1", "run_dir": str(tmp_path / "run")}


def test_missing_file_raises(tmp_path, make_ctx):
    with pytest.raises(IntakeError):
        intake_prd(_state(tmp_path), make_ctx())


def test_empty_and_whitespace_files_raise(tmp_path, make_ctx):
    with pytest.raises(IntakeError):
        intake_prd(_state(tmp_path, raw=b""), make_ctx())
    with pytest.raises(IntakeError):
        intake_prd(_state(tmp_path, text=" \n\t \n", name="ws.md"), make_ctx())


def test_oversized_file_raises(tmp_path, make_ctx):
    # 21,000 estimated tokens = 84,000 bytes at bytes/4
    with pytest.raises(IntakeError):
        intake_prd(_state(tmp_path, raw=b"a" * 84_000), make_ctx())
    # exactly at the cap passes
    intake_prd(_state(tmp_path, raw=b"a" * 80_000, name="ok.md"), make_ctx())


def test_one_line_prd_passes_and_course_grounding_is_not_run(tmp_path, make_ctx):
    out = intake_prd(_state(tmp_path, text="Predict churn."), make_ctx())
    assert out["course_grounding"] == "not_run"
    assert out["slug"] == "prd"


def test_sha256_matches_the_bytes(tmp_path, make_ctx):
    data = b"Predict churn.\n"
    out = intake_prd(_state(tmp_path, raw=data), make_ctx())
    assert out["prd_sha256"] == hashlib.sha256(data).hexdigest()


def test_intake_creates_run_dir_and_opens_the_trace(tmp_path, make_ctx):
    ctx = make_ctx()
    out = intake_prd(_state(tmp_path, text="Predict churn."), ctx)
    assert (tmp_path / "run" / "trace.jsonl").exists()
    assert out["run_dir"] == str((tmp_path / "run").resolve())


def test_default_run_dir_comes_from_slug_and_run_id(tmp_path, make_ctx):
    state = _state(tmp_path, text="Predict churn.")
    del state["run_dir"]
    ctx = make_ctx()
    ctx.repo_root = tmp_path
    out = intake_prd(state, ctx)
    assert out["run_dir"] == str((tmp_path / "designs" / "prd-r1").resolve())


def test_existing_slug_is_kept(tmp_path, make_ctx):
    state = _state(tmp_path, text="Predict churn.") | {"slug": "chosen"}
    assert intake_prd(state, make_ctx())["slug"] == "chosen"


def _route(started, text):
    state, ctx = started(text)
    return route_track(state, ctx)


def test_track_line_routes_with_source_rule(started):
    out = _route(started, "Track: ml\n\nPredict which invoices will be paid late.")
    assert out["track"] == "ml" and out["track_source"] == "rule"


def test_ml_vocabulary_routes_ml(started):
    out = _route(started, "We need a train/test split, AUC and a tabular dataset of invoices.")
    assert out["track"] == "ml"
    assert out["track_signals"]["ml_hits"] >= 2


def test_one_sentence_product_prd_abstains(started):
    out = _route(started, "A friendly assistant for our customers.")
    assert out["track"] is None and out["track_source"] is None
    assert out["track_signals"]["ml_hits"] == 0


def test_one_ml_pattern_abstains_and_counts_one_hit(started):
    out = _route(started, "A tool that reports AUC for our customer assistant.")
    assert out["track"] is None
    assert out["track_signals"]["ml_hits"] == 1


def test_track_signals_is_the_public_contract_the_node_reads():
    result = track_signals("train/test split and a system prompt")
    assert isinstance(result, TrackSignals)
    assert isinstance(result.ml_hits, int) and isinstance(result.agent_hits, int)
    assert result.track is None or result.track in ("agent", "ml")
    assert isinstance(result.reason, str) and result.reason


def test_the_node_imports_nothing_private_from_review():
    import ast
    import inspect

    from prototyper.nodes import track

    names = [
        alias.name
        for node in ast.walk(ast.parse(inspect.getsource(track)))
        if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("review")
        for alias in node.names
    ]
    assert names and not [n for n in names if n.startswith("_")]


def _prd_state(tmp_path, ctx, raw):
    state = _state(tmp_path, raw=raw)
    state.update(intake_prd(state, ctx))
    return state


def test_non_utf8_prd_is_rejected_at_intake_naming_the_file(tmp_path, make_ctx):
    raw = "Our \u201cquoted\u201d caf\u00e9 assistant for support".encode("cp1252")
    with pytest.raises(IntakeError, match=r"not valid UTF-8.*prd\.md"):
        intake_prd(_state(tmp_path, raw=raw), make_ctx())


def test_intake_writes_a_snapshot_and_records_its_relative_path(tmp_path, make_ctx):
    data = b"Predict churn from tabular records.\r\n"
    out = intake_prd(_state(tmp_path, raw=data), make_ctx())
    snap = tmp_path / "run" / out["prd_snapshot"]
    assert not out["prd_snapshot"].startswith("/") and snap.read_bytes() == data  # byte-exact


def test_editing_the_original_after_intake_changes_nothing_downstream(tmp_path, make_ctx):
    ctx = make_ctx()
    state = _prd_state(tmp_path, ctx, b"Predict churn from tabular records.\n")
    Path(state["prd_path"]).write_text("Totally different text now.\n", encoding="utf-8")
    assert read_prd(state) == "Predict churn from tabular records.\n"


def test_tampered_snapshot_raises(tmp_path, make_ctx):
    state = _prd_state(tmp_path, make_ctx(), b"Predict churn from tabular records.\n")
    (tmp_path / "run" / state["prd_snapshot"]).write_text("edited\n", encoding="utf-8")
    with pytest.raises(NodeFailed, match="sha256"):
        read_prd(state)


def test_missing_snapshot_raises_and_does_not_fall_back_to_the_original(tmp_path, make_ctx):
    state = _prd_state(tmp_path, make_ctx(), b"Predict churn from tabular records.\n")
    (tmp_path / "run" / state["prd_snapshot"]).unlink()
    with pytest.raises(NodeFailed, match="missing"):
        read_prd(state)
    with pytest.raises(NodeFailed):
        read_prd({k: v for k, v in state.items() if k != "prd_snapshot"})


def test_oversized_file_is_rejected_before_it_is_read(tmp_path, make_ctx, monkeypatch):
    state = _state(tmp_path, raw=b"a" * 80_004)  # one token over the cap

    def boom(self):
        raise AssertionError("read_bytes reached for an oversized file")

    monkeypatch.setattr(Path, "read_bytes", boom)
    with pytest.raises(IntakeError, match="cap"):
        intake_prd(state, make_ctx())


def test_slug_is_in_writers_for_intake_only_and_not_cli_only():
    assert "slug" in WRITERS["intake_prd"] and "slug" not in SET_BY_CLI
