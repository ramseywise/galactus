"""Slice 1a-iii: the ingest command end to end (cases 11 to 24, 39, 43, 46 to 48, 50 to 52)."""

from __future__ import annotations

import ast
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
from document_assistant import gateway as gateway_module
from document_assistant import stores
from document_assistant.config import SHIPPED_CONFIG, BudgetUnreadable
from document_assistant.gateway import FakeGateway
from document_assistant.ingest import pipeline
from document_assistant.ingest.pipeline import (
    IngestReport,
    LiveCapNotZero,
    build_gateway,
    run_ingest,
)
from document_assistant.records import GatewayResponse

pytest_plugins = ["da_shared_fixtures"]
pytestmark = pytest.mark.usefixtures("_offline")

DA_ROOT = Path(__file__).resolve().parents[1]
SRC = DA_ROOT / "src"
PKG = SRC / "document_assistant"
REPORT = pipeline.REPORT_NAME


# --- helpers ---------------------------------------------------------------------------------


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def rows(db: Path, sql: str, params: Sequence[Any] = ()) -> list[tuple[Any, ...]]:
    conn = sqlite3.connect(db)
    try:
        return conn.execute(sql, params).fetchall()
    finally:
        conn.close()


def run_main(capsys: pytest.CaptureFixture[str], *argv: str | Path) -> tuple[int, str, str]:
    code = pipeline.main([str(a) for a in argv])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def load_report(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text("utf-8"))


def copy_corpus(corpus_seed0: Path, dest: Path) -> Path:
    import shutil

    shutil.copytree(corpus_seed0 / "corpus", dest)
    return dest


def hand_corpus(corpus_seed0: Path, dest: Path) -> Path:
    """One invoice, one contract, one free-text note: the note is unplaceable by rules."""
    src = corpus_seed0 / "corpus" / "c1"
    for rel in ("invoice/c1-invoice-001.txt", "contract/c1-contract-001.txt"):
        target = dest / "c1" / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((src / rel).read_bytes())
    note = dest / "c1" / "misc" / "c1-note-001.txt"
    note.parent.mkdir(parents=True, exist_ok=True)
    note.write_text("Meeting notes\nNothing structured here.\n", "utf-8")
    return dest


def out_dir(tmp_path: Path, name: str = "out") -> Path:
    path = tmp_path / name
    path.mkdir()
    return path


class StubGateway:
    def __init__(self, exc: BaseException) -> None:
        self.exc = exc
        self.calls = 0

    def complete(self, messages: Any, *, system: Any = None, tools: Any = None) -> Any:
        self.calls += 1
        raise self.exc


def use_gateway(monkeypatch: pytest.MonkeyPatch, gw: Any) -> None:
    monkeypatch.setattr(pipeline, "build_gateway", lambda *a, **k: gw)


def listing(path: Path) -> list[str]:
    return sorted(p.name for p in path.iterdir())


# --- case 11 ---------------------------------------------------------------------------------


def test_case11_full_ingest_counts(corpus_seed0: Path, ingested_seed0: Any) -> None:
    gold = json.loads((corpus_seed0 / "gold" / "documents.json").read_text("utf-8"))
    clauses = sum(len(r["clauses"]) for r in gold if r["type"] == "contract")
    report = ingested_seed0.report
    assert ingested_seed0.exit_code == 0
    assert report["counts"] == {
        "documents": 300,
        "contract": 45,
        "invoice": 120,
        "receipt": 120,
        "workbook": 15,
        "other": 0,
        "unclassified": 0,
        "errors": 0,
        "chunks": clauses,
    }
    assert report["unclassified"] == [] and report["errors"] == []
    assert report["skipped_hidden"] == 0
    assert {c: v["documents"] for c, v in report["by_company"].items()} == {
        "c1": 100,
        "c2": 100,
        "c3": 100,
    }
    counts = report["counts"]
    types = ("contract", "invoice", "receipt", "workbook", "other", "unclassified")
    assert counts["documents"] == sum(counts[t] for t in types)
    text = ingested_seed0.report_path.read_text("utf-8")
    assert IngestReport(**json.loads(text)).to_json() == text


# --- case 12 ---------------------------------------------------------------------------------


def test_case12_rows_against_gold(corpus_seed0: Path, ingested_seed0: Any) -> None:
    gold = json.loads((corpus_seed0 / "gold" / "documents.json").read_text("utf-8"))
    db = ingested_seed0.db
    for rec in gold:
        row = rows(
            db,
            "SELECT type, path, raw_text FROM documents WHERE company = ? AND doc_id = ?",
            (rec["company"], rec["doc_id"]),
        )
        assert len(row) == 1, rec["doc_id"]
        want_path = rec["path"].removeprefix("corpus/")
        assert row[0][:2] == (rec["type"], want_path)
        assert row[0][2] == (corpus_seed0 / rec["path"]).read_text("utf-8")
        got = rows(
            db,
            "SELECT clause_id, ordinal, title, text, counterparty FROM chunks "
            "WHERE company = ? AND doc_id = ? ORDER BY ordinal",
            (rec["company"], rec["doc_id"]),
        )
        if rec["type"] == "contract":
            assert got == [
                (c["clause_id"], i, c["title"], c["text"], rec["counterparty"])
                for i, c in enumerate(rec["clauses"], start=1)
            ]
        else:
            assert got == []
    orphans = rows(
        db,
        "SELECT COUNT(*) FROM chunks c LEFT JOIN documents d "
        "ON c.company = d.company AND c.doc_id = d.doc_id WHERE d.type IS NOT 'contract'",
    )
    assert orphans == [(0,)]


# --- case 13 ---------------------------------------------------------------------------------


def dump(db: Path) -> tuple[list[tuple[Any, ...]], list[tuple[Any, ...]]]:
    return (
        rows(db, "SELECT * FROM documents ORDER BY company, doc_id"),
        rows(db, "SELECT * FROM chunks ORDER BY company, doc_id, clause_id"),
    )


def test_case13_no_model_and_identical(
    corpus_seed0: Path, ingested_seed0: Any, tmp_path: Path
) -> None:
    gw = FakeGateway([])
    report = run_ingest(corpus_seed0 / "corpus", tmp_path / "again.sqlite", gateway=gw)
    assert gw.calls == []
    assert report.to_json() == ingested_seed0.report_path.read_text("utf-8")
    assert dump(tmp_path / "again.sqlite") == dump(ingested_seed0.db)


# --- case 14 ---------------------------------------------------------------------------------


def test_case14_gold_stays_out_of_reach(
    corpus_seed0: Path, ingested_seed0: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    files = [PKG / "stores.py", *sorted((PKG / "ingest").rglob("*.py"))]
    assert len(files) == 6
    for f in files:
        assert "gold" not in f.read_text("utf-8"), f
    lone = copy_corpus(corpus_seed0, tmp_path / "alone" / "corpus")
    assert not (lone.parent / "gold").exists()
    out = out_dir(tmp_path)
    code, _, _ = run_main(capsys, "--corpus", lone, "--db", out / "da.sqlite")
    assert code == 0
    assert (out / REPORT).read_text("utf-8") == ingested_seed0.report_path.read_text("utf-8")


# --- case 15 ---------------------------------------------------------------------------------


def test_case15_invalid_utf8(
    corpus_seed0: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    corpus = copy_corpus(corpus_seed0, tmp_path / "corpus")
    bad = corpus / "c1" / "invoice" / "c1-invoice-001.txt"
    bad.write_bytes(b"\xff\xfe\x00bad")
    out1 = out_dir(tmp_path, "o1")
    code, _, _ = run_main(capsys, "--corpus", corpus, "--db", out1 / "da.sqlite")
    report = load_report(out1 / REPORT)
    assert code == 6
    assert report["counts"]["documents"] == 299 and report["counts"]["invoice"] == 119
    assert report["unclassified"] == []
    (entry,) = report["errors"]
    assert entry["path"] == "c1/invoice/c1-invoice-001.txt"
    assert entry["company"] == "c1" and entry["reason"] == "unreadable" and entry["detail"]
    assert rows(out1 / "da.sqlite", "SELECT 1 FROM documents WHERE doc_id = 'c1-invoice-001'") == []
    out2 = out_dir(tmp_path, "o2")
    code, _, _ = run_main(capsys, "--corpus", corpus, "--db", out2 / "da.sqlite", "--accept-errors")
    assert code == 0
    assert (out2 / REPORT).read_bytes() == (out1 / REPORT).read_bytes()


# --- case 16 ---------------------------------------------------------------------------------


def _replace_invoice(corpus: Path, data: bytes) -> None:
    (corpus / "c1" / "invoice" / "c1-invoice-001.txt").write_bytes(data)


def _empty(corpus: Path) -> None:
    _replace_invoice(corpus, b"")


def _cut_clause(corpus: Path) -> None:
    path = corpus / "c1" / "contract" / "c1-contract-001.txt"
    lines = path.read_text("utf-8").split("\n")
    at = next(i for i, line in enumerate(lines) if line.startswith("[c1-contract-001-k02]"))
    del lines[at + 1]
    path.write_text("\n".join(lines), "utf-8")


def _no_total(corpus: Path) -> None:
    path = corpus / "c1" / "invoice" / "c1-invoice-001.txt"
    lines = path.read_text("utf-8").rstrip("\n").split("\n")
    path.write_text("\n".join(lines[:-1]) + "\n", "utf-8")


def _contrat_header(corpus: Path) -> None:
    path = corpus / "c1" / "contract" / "c1-contract-001.txt"
    path.write_text(path.read_text("utf-8").replace("Contract:", "Contrat:", 1), "utf-8")


def _md_file(corpus: Path) -> None:
    (corpus / "c1" / "invoice" / "notes.md").write_text("# notes\n", "utf-8")


def _symlink(corpus: Path) -> None:
    os.symlink(
        corpus / "c1" / "invoice" / "c1-invoice-002.txt", corpus / "c1" / "invoice" / "c1-link.txt"
    )


def _too_big(corpus: Path) -> None:
    _replace_invoice(corpus, b"x" * (pipeline.MAX_FILE_BYTES + 1))


def _duplicate(corpus: Path) -> None:
    target = corpus / "c1" / "zzz" / "c1-invoice-001.txt"
    target.parent.mkdir()
    target.write_bytes((corpus / "c1" / "invoice" / "c1-invoice-001.txt").read_bytes())


def _wrong_prefix(corpus: Path) -> None:
    (corpus / "c1" / "invoice" / "c2-invoice-001.txt").write_bytes(
        (corpus / "c1" / "invoice" / "c1-invoice-001.txt").read_bytes()
    )


def _spaced_company(name: str):
    def mutate(corpus: Path) -> None:
        target = corpus / name / "invoice" / f"{name}-invoice-001.txt"
        target.parent.mkdir(parents=True)
        target.write_bytes((corpus / "c1" / "invoice" / "c1-invoice-001.txt").read_bytes())

    return mutate


CASE16 = {
    "empty": (_empty, "unreadable", 299),
    "cut clause": (_cut_clause, "unreadable", 299),
    "no total": (_no_total, "unreadable", 299),
    "contrat header": (_contrat_header, "unreadable", 299),
    "md suffix": (_md_file, "unsupported", 300),
    "symlink": (_symlink, "unsupported", 300),
    "too big": (_too_big, "unreadable", 299),
    "duplicate": (_duplicate, "duplicate", 300),
    "wrong prefix": (_wrong_prefix, "invalid_name", 300),
    "spaced company": (_spaced_company("c 1 "), "invalid_name", 300),
    "trailing space company": (_spaced_company("C1 "), "invalid_name", 300),
}


@pytest.mark.parametrize("name", list(CASE16))
def test_case16_other_per_file_errors(
    name: str, corpus_seed0: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    mutate, reason, stored = CASE16[name]
    corpus = copy_corpus(corpus_seed0, tmp_path / "corpus")
    mutate(corpus)
    out = out_dir(tmp_path)
    code, _, _ = run_main(capsys, "--corpus", corpus, "--db", out / "da.sqlite")
    report = load_report(out / REPORT)
    assert code == 6
    (entry,) = report["errors"]
    assert entry["reason"] == reason
    assert report["counts"]["documents"] == stored == report["counts"]["documents"]
    assert rows(out / "da.sqlite", "SELECT COUNT(*) FROM documents") == [(stored,)]
    if name == "duplicate":
        assert entry["detail"] == "duplicate doc_id"
        stored_path = rows(
            out / "da.sqlite", "SELECT path FROM documents WHERE doc_id = 'c1-invoice-001'"
        )
        assert stored_path == [("c1/invoice/c1-invoice-001.txt",)]
    if name in ("spaced company", "trailing space company"):
        assert (
            rows(out / "da.sqlite", "SELECT 1 FROM documents WHERE company NOT IN ('c1','c2','c3')")
            == []
        )
    if name in ("empty", "cut clause", "no total", "contrat header", "too big"):
        gone = "c1-contract-001" if name in ("cut clause", "contrat header") else "c1-invoice-001"
        assert rows(out / "da.sqlite", "SELECT 1 FROM documents WHERE doc_id = ?", (gone,)) == []


def test_case16_hidden_entries_are_counted_not_read(
    corpus_seed0: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    corpus = copy_corpus(corpus_seed0, tmp_path / "corpus")
    (corpus / "c1" / ".DS_Store").write_bytes(b"\x00junk")
    cache = corpus / "c1" / ".cache"
    cache.mkdir()
    (cache / "c1-invoice-900.txt").write_text("INVOICE\n", "utf-8")
    (cache / "c1-invoice-901.txt").write_text("INVOICE\n", "utf-8")
    out = out_dir(tmp_path)
    code, _, _ = run_main(capsys, "--corpus", corpus, "--db", out / "da.sqlite")
    report = load_report(out / REPORT)
    assert code == 0
    assert report["skipped_hidden"] == 2 and report["errors"] == []
    assert report["counts"]["documents"] == 300


def test_case16_integrity_error_is_not_caught(
    corpus_seed0: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Forgetful(set):  # type: ignore[type-arg]
        def __contains__(self, item: object) -> bool:
            return False

    monkeypatch.setattr(pipeline, "_new_seen", lambda: Forgetful())
    corpus = copy_corpus(corpus_seed0, tmp_path / "corpus")
    _duplicate(corpus)
    out = out_dir(tmp_path)
    with pytest.raises(sqlite3.IntegrityError):
        pipeline.main(["--corpus", str(corpus), "--db", str(out / "da.sqlite")])
    assert listing(out) == []


# --- case 17 ---------------------------------------------------------------------------------


def test_case17_unplaceable_document(
    corpus_seed0: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    corpus = hand_corpus(corpus_seed0, tmp_path / "corpus")
    out1 = out_dir(tmp_path, "o1")
    code, stdout, _ = run_main(capsys, "--corpus", corpus, "--db", out1 / "da.sqlite")
    assert code == 5
    assert stdout.startswith("ingested 3 documents (")
    db = out1 / "da.sqlite"
    note = rows(
        db,
        "SELECT type, unclassified_reason, raw_text FROM documents WHERE doc_id = 'c1-note-001'",
    )
    assert note == [
        ("unclassified", "live_calls_not_approved", "Meeting notes\nNothing structured here.\n")
    ]
    assert rows(db, "SELECT COUNT(*) FROM chunks WHERE doc_id = 'c1-note-001'") == [(0,)]
    assert rows(db, "SELECT COUNT(*) FROM documents WHERE type = 'other'") == [(0,)]
    report = load_report(out1 / REPORT)
    assert report["unclassified"] == [
        {
            "doc_id": "c1-note-001",
            "company": "c1",
            "path": "c1/misc/c1-note-001.txt",
            "reason": "live_calls_not_approved",
        }
    ]
    assert report["counts"]["unclassified"] == 1 and report["counts"]["documents"] == 3
    out2 = out_dir(tmp_path, "o2")
    code, _, _ = run_main(
        capsys, "--corpus", corpus, "--db", out2 / "da.sqlite", "--accept-unclassified"
    )
    assert code == 0
    assert (out2 / REPORT).read_bytes() == (out1 / REPORT).read_bytes()


# --- case 18 ---------------------------------------------------------------------------------


def _config(tmp_path: Path, text: str, name: str = "cfg.json") -> Path:
    path = tmp_path / name
    path.write_text(text, "utf-8")
    return path


def _spy(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    calls: list[str] = []

    def factory(*a: Any, **k: Any) -> Any:
        calls.append("client")
        raise AssertionError("no client may be built")

    real_classify = pipeline.classify

    def spy_classify(*a: Any, **k: Any) -> Any:
        calls.append("classify")
        return real_classify(*a, **k)

    monkeypatch.setattr(gateway_module, "_default_client_factory", factory)
    monkeypatch.setattr(pipeline, "classify", spy_classify)
    return calls


def test_case18_missing_cap_refuses_the_run(
    corpus_seed0: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    corpus = hand_corpus(corpus_seed0, tmp_path / "corpus")
    calls = _spy(monkeypatch)
    no_cap = {k: v for k, v in SHIPPED_CONFIG.items() if k != "live_cap_usd"}
    for label, text in {
        "no cap": json.dumps(no_cap),
        "not json": "{nope",
        "list": "[1, 2]",
        "unknown key": json.dumps({**SHIPPED_CONFIG, "surprise": 1}),
    }.items():
        out = out_dir(tmp_path, label.replace(" ", "_"))
        cfg = _config(tmp_path, text, label.replace(" ", "_") + ".json")
        code, _, err = run_main(
            capsys, "--corpus", corpus, "--db", out / "da.sqlite", "--config", cfg
        )
        assert code == 2, label
        assert len(err.strip().splitlines()) == 1, label
        assert listing(out) == [], label
    assert calls == []


def test_case18_budget_unreadable_per_document(
    corpus_seed0: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    corpus = hand_corpus(corpus_seed0, tmp_path / "corpus")
    stub = StubGateway(BudgetUnreadable("cannot read the spend total"))
    report = run_ingest(corpus, tmp_path / "a.sqlite", gateway=stub)
    assert report.counts["documents"] == 3
    assert [(u.doc_id, u.reason) for u in report.unclassified] == [
        ("c1-note-001", "budget_unreadable")
    ]
    assert stub.calls == 1
    use_gateway(monkeypatch, StubGateway(BudgetUnreadable("again")))
    out = out_dir(tmp_path)
    code, _, _ = run_main(capsys, "--corpus", corpus, "--db", out / "da.sqlite")
    assert code == 5


# --- case 19 ---------------------------------------------------------------------------------


def test_case19_six_beats_five(
    corpus_seed0: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    corpus = hand_corpus(corpus_seed0, tmp_path / "corpus")
    (corpus / "c1" / "invoice" / "c1-invoice-002.txt").write_bytes(b"\xff\xfe")
    cases = [((), 6), (("--accept-errors",), 5), (("--accept-unclassified",), 6)]
    cases.append((("--accept-errors", "--accept-unclassified"), 0))
    texts = []
    for i, (flags, want) in enumerate(cases):
        out = out_dir(tmp_path, f"o{i}")
        code, _, _ = run_main(capsys, "--corpus", corpus, "--db", out / "da.sqlite", *flags)
        assert code == want, flags
        texts.append((out / REPORT).read_text("utf-8"))
    assert len(set(texts)) == 1
    report = json.loads(texts[0])
    assert len(report["unclassified"]) == 1 and len(report["errors"]) == 1


def test_case19_full_corpus_copy(
    corpus_seed0: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    corpus = copy_corpus(corpus_seed0, tmp_path / "corpus")
    (corpus / "c1" / "invoice" / "c1-invoice-001.txt").write_bytes(b"\xff")
    (corpus / "c1" / "misc").mkdir()
    (corpus / "c1" / "misc" / "c1-note-001.txt").write_text("free text\n", "utf-8")
    out = out_dir(tmp_path)
    code, _, _ = run_main(capsys, "--corpus", corpus, "--db", out / "da.sqlite")
    assert code == 6
    report = load_report(out / REPORT)
    assert len(report["errors"]) == 1 and len(report["unclassified"]) == 1


# --- case 20 ---------------------------------------------------------------------------------


def test_case20_other_is_never_stored(corpus_seed0: Path, tmp_path: Path) -> None:
    corpus = hand_corpus(corpus_seed0, tmp_path / "corpus")
    gw = FakeGateway([GatewayResponse(text="other")])
    report = run_ingest(corpus, tmp_path / "a.sqlite", gateway=gw)
    assert [(u.doc_id, u.reason) for u in report.unclassified] == [
        ("c1-note-001", "reply_unusable")
    ]
    assert report.counts["other"] == 0 and report.counts["chunks"] > 0
    assert rows(
        tmp_path / "a.sqlite", "SELECT COUNT(*) FROM chunks WHERE doc_id = 'c1-note-001'"
    ) == [(0,)]
    report = run_ingest(
        corpus, tmp_path / "b.sqlite", gateway=FakeGateway([GatewayResponse(text="banana")])
    )
    assert [u.reason for u in report.unclassified] == ["reply_unusable"]


def test_case20_main_over_scripted_gateways(
    corpus_seed0: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    corpus = hand_corpus(corpus_seed0, tmp_path / "corpus")
    use_gateway(monkeypatch, FakeGateway([GatewayResponse(text="other")]))
    out = out_dir(tmp_path, "o1")
    assert run_main(capsys, "--corpus", corpus, "--db", out / "da.sqlite")[0] == 5
    use_gateway(monkeypatch, FakeGateway([GatewayResponse(text="contract")]))
    out = out_dir(tmp_path, "o2")
    code, _, _ = run_main(capsys, "--corpus", corpus, "--db", out / "da.sqlite")
    assert code == 6
    (entry,) = load_report(out / REPORT)["errors"]
    assert entry["reason"] == "unreadable" and entry["path"] == "c1/misc/c1-note-001.txt"
    use_gateway(monkeypatch, FakeGateway([GatewayResponse(text="banana")]))
    out = out_dir(tmp_path, "o3")
    assert run_main(capsys, "--corpus", corpus, "--db", out / "da.sqlite")[0] == 5


def test_case20_unexpected_gateway_error_propagates(corpus_seed0: Path, tmp_path: Path) -> None:
    corpus = hand_corpus(corpus_seed0, tmp_path / "corpus")
    out = out_dir(tmp_path)
    with pytest.raises(RuntimeError):
        run_ingest(corpus, out / "da.sqlite", gateway=StubGateway(RuntimeError("boom")))
    assert listing(out) == []


# --- case 21 ---------------------------------------------------------------------------------


def test_case21_existing_db_is_refused(
    corpus_seed0: Path, ingested_seed0: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = out_dir(tmp_path)
    corpus = hand_corpus(corpus_seed0, tmp_path / "corpus")
    assert run_main(capsys, "--corpus", corpus, "--db", out / "da.sqlite")[0] == 5
    before = (sha(out / "da.sqlite"), sha(out / REPORT))
    code, _, err = run_main(capsys, "--corpus", corpus, "--db", out / "da.sqlite")
    assert code == 2 and len(err.strip().splitlines()) == 1
    assert (sha(out / "da.sqlite"), sha(out / REPORT)) == before
    assert listing(out) == ["da.sqlite", REPORT]


def test_case21_bad_paths_and_usage(
    corpus_seed0: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    corpus = hand_corpus(corpus_seed0, tmp_path / "corpus")
    out = out_dir(tmp_path)
    afile = tmp_path / "afile"
    afile.write_text("x", "utf-8")
    assert run_main(capsys, "--corpus", tmp_path / "missing", "--db", out / "d.sqlite")[0] == 2
    assert run_main(capsys, "--corpus", afile, "--db", out / "d.sqlite")[0] == 2
    assert run_main(capsys, "--corpus", corpus, "--db", tmp_path / "nodir" / "d.sqlite")[0] == 2
    assert listing(out) == [] and not (tmp_path / "nodir").exists()
    for argv in ([], ["--corpus", str(corpus)], ["--bogus"]):
        with pytest.raises(SystemExit) as exc:
            pipeline.main(argv)
        assert exc.value.code == 2
    capsys.readouterr()


# --- case 22 ---------------------------------------------------------------------------------


def test_case22_entry_point(corpus_seed0: Path, tmp_path: Path) -> None:
    corpus = hand_corpus(corpus_seed0, tmp_path / "corpus")
    env = {**os.environ, "PYTHONPATH": str(SRC)}
    base = [sys.executable, "-m", "document_assistant.ingest.pipeline", "--corpus", str(corpus)]
    first = subprocess.run(
        [*base, "--db", str(out_dir(tmp_path, "o1") / "da.sqlite")],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert first.returncode == 5, first.stderr
    assert first.stdout.startswith("ingested 3 documents (")
    second = subprocess.run(
        [*base, "--db", str(out_dir(tmp_path, "o2") / "da.sqlite"), "--accept-unclassified"],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert second.returncode == 0, second.stderr
    assert "1 unclassified, 0 errors" in second.stdout


# --- case 23 ---------------------------------------------------------------------------------


def test_case23_perturbed_corpus(ingested_seed0: Any, ingested_perturbed: Any) -> None:
    assert ingested_perturbed.exit_code == 0
    counts = ingested_perturbed.report["counts"]
    base = ingested_seed0.report["counts"]
    assert counts["documents"] == 301 and counts["contract"] == 46 and counts["invoice"] == 120
    assert ingested_perturbed.report["by_company"]["c2"]["documents"] == 101
    assert counts["chunks"] == base["chunks"] + 3


# --- case 24 ---------------------------------------------------------------------------------


def _imports(path: Path) -> list[str]:
    names: list[str] = []
    for node in ast.walk(ast.parse(path.read_text("utf-8"))):
        if isinstance(node, ast.Import):
            names += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            names.append(("." * node.level) + (node.module or ""))
            names += [f"{node.module}.{a.name}" for a in node.names]
    return names


def test_case24_layers() -> None:
    assert not any("ingest" in n for n in _imports(PKG / "stores.py"))
    for path in PKG.rglob("*.py"):
        assert not any(n == "evals" or n.startswith("evals.") for n in _imports(path)), path


# --- case 39 ---------------------------------------------------------------------------------


class Probe:
    """Records the state of the db and its temp at the moment the gateway is called."""

    def __init__(self, db: Path) -> None:
        self.db = db
        self.states: list[tuple[bool, bool]] = []

    def complete(self, messages: Any, *, system: Any = None, tools: Any = None) -> Any:
        partial = self.db.with_name(self.db.name + ".partial")
        self.states.append((self.db.exists(), partial.exists()))
        return GatewayResponse(text="banana")


def test_case39a_published_db_is_complete(
    corpus_seed0: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    corpus = hand_corpus(corpus_seed0, tmp_path / "corpus")
    out = out_dir(tmp_path)
    db = out / "da.sqlite"
    probe = Probe(db)
    use_gateway(monkeypatch, probe)
    assert run_main(capsys, "--corpus", corpus, "--db", db)[0] == 5
    assert probe.states == [(False, True)]
    assert not db.with_name("da.sqlite.partial").exists()
    stores.Stores(db)
    assert rows(db, "SELECT key, value FROM meta") == [("ingest_complete", "1")]


def test_case39b_crash_leaves_nothing(corpus_seed0: Path, tmp_path: Path) -> None:
    corpus = hand_corpus(corpus_seed0, tmp_path / "corpus")
    out = out_dir(tmp_path)
    with pytest.raises(RuntimeError):
        run_ingest(corpus, out / "da.sqlite", gateway=StubGateway(RuntimeError("boom")))
    assert listing(out) == []


def test_case39c_leftover_partial_is_refused(
    corpus_seed0: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    corpus = hand_corpus(corpus_seed0, tmp_path / "corpus")
    out = out_dir(tmp_path)
    left = out / "da.sqlite.partial"
    left.write_bytes(b"someone else's run")
    code, _, err = run_main(capsys, "--corpus", corpus, "--db", out / "da.sqlite")
    assert code == 2
    assert len(err.strip().splitlines()) == 1 and "da.sqlite.partial" in err
    assert left.read_bytes() == b"someone else's run"
    assert listing(out) == ["da.sqlite.partial"]


def test_case39d_zero_candidates_is_refused(
    corpus_seed0: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    only_dirs = tmp_path / "dirs"
    (only_dirs / "c1" / "invoice").mkdir(parents=True)
    only_hidden = tmp_path / "hidden"
    (only_hidden / "c1").mkdir(parents=True)
    (only_hidden / "c1" / ".DS_Store").write_bytes(b"x")
    (only_hidden / ".git").mkdir()
    empty = tmp_path / "empty"
    empty.mkdir()
    for i, corpus in enumerate((only_dirs, only_hidden, empty)):
        out = out_dir(tmp_path, f"o{i}")
        code, _, err = run_main(capsys, "--corpus", corpus, "--db", out / "da.sqlite")
        assert code == 2 and len(err.strip().splitlines()) == 1
        assert listing(out) == []


def test_case39e_only_a_bad_file_is_not_empty(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    corpus = tmp_path / "corpus"
    (corpus / "c1" / "x").mkdir(parents=True)
    (corpus / "c1" / "x" / "c1-x-001.txt").write_bytes(b"\xff\xfe")
    out = out_dir(tmp_path)
    code, _, _ = run_main(capsys, "--corpus", corpus, "--db", out / "da.sqlite")
    assert code == 6
    assert rows(out / "da.sqlite", "SELECT COUNT(*) FROM documents") == [(0,)]
    stores.Stores(out / "da.sqlite")


def test_case39f_store_without_marker_is_refused(tmp_path: Path) -> None:
    db = tmp_path / "crashed.sqlite"
    conn = sqlite3.connect(db)
    conn.executescript(stores.SCHEMA)
    conn.close()
    with pytest.raises(stores.StoreUnreadable):
        stores.Stores(db)


# --- case 43 ---------------------------------------------------------------------------------

BAD_CAPS = ["5", "0.01", "-1", '"0"', "null", "false", "NaN", "1e-9"]


@pytest.mark.parametrize("cap", BAD_CAPS)
def test_case43_non_zero_cap_is_refused(
    cap: str,
    corpus_seed0: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    corpus = hand_corpus(corpus_seed0, tmp_path / "corpus")
    calls = _spy(monkeypatch)
    cfg = _config(tmp_path, '{"live_cap_usd": ' + cap + "}")
    out = out_dir(tmp_path)
    code, _, err = run_main(capsys, "--corpus", corpus, "--db", out / "da.sqlite", "--config", cfg)
    assert code == 2 and len(err.strip().splitlines()) == 1
    assert listing(out) == []
    counted: list[int] = []
    with pytest.raises(LiveCapNotZero):
        build_gateway(cfg, client_factory=lambda **k: counted.append(1))
    assert calls == [] and counted == []


@pytest.mark.parametrize("cap", ["0", "0.0"])
def test_case43_zero_cap_is_accepted(
    cap: str, corpus_seed0: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    corpus = hand_corpus(corpus_seed0, tmp_path / "corpus")
    cfg = _config(tmp_path, '{"live_cap_usd": ' + cap + "}")
    out = out_dir(tmp_path)
    assert run_main(capsys, "--corpus", corpus, "--db", out / "da.sqlite", "--config", cfg)[0] == 5
    out = out_dir(tmp_path, "default")
    assert run_main(capsys, "--corpus", corpus, "--db", out / "da.sqlite")[0] == 5


# --- case 46 ---------------------------------------------------------------------------------


def test_case46_report_parent_and_leftovers(
    corpus_seed0: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    corpus = hand_corpus(corpus_seed0, tmp_path / "corpus")
    out = out_dir(tmp_path)
    missing = tmp_path / "nowhere" / "r.json"
    code, _, err = run_main(
        capsys, "--corpus", corpus, "--db", out / "da.sqlite", "--report", missing
    )
    assert code == 2 and len(err.strip().splitlines()) == 1
    assert listing(out) == [] and not missing.parent.exists()
    existing = out / "r.json"
    existing.write_bytes(b"old report")
    code, _, _ = run_main(
        capsys, "--corpus", corpus, "--db", out / "da.sqlite", "--report", existing
    )
    assert code == 2 and existing.read_bytes() == b"old report"
    assert listing(out) == ["r.json"]
    existing.unlink()
    left = out / "r.json.partial"
    left.write_bytes(b"leftover")
    code, _, err = run_main(
        capsys, "--corpus", corpus, "--db", out / "da.sqlite", "--report", out / "r.json"
    )
    assert code == 2 and "r.json.partial" in err and left.read_bytes() == b"leftover"
    assert listing(out) == ["r.json.partial"]


# --- case 47 ---------------------------------------------------------------------------------


def test_case47a_file_planted_at_db(
    corpus_seed0: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    corpus = hand_corpus(corpus_seed0, tmp_path / "corpus")
    out = out_dir(tmp_path)
    db, report = out / "da.sqlite", out / "r.json"

    def hook(target: Path) -> None:
        if target == db:
            db.write_bytes(b"planted")

    monkeypatch.setattr(pipeline, "_before_publish", hook)
    code, _, err = run_main(capsys, "--corpus", corpus, "--db", db, "--report", report)
    assert code == 2
    assert db.read_bytes() == b"planted"
    assert (out / "da.sqlite.partial").exists() and "da.sqlite.partial" in err
    assert not report.exists()


def test_case47b_file_planted_at_report(
    corpus_seed0: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    corpus = hand_corpus(corpus_seed0, tmp_path / "corpus")
    out = out_dir(tmp_path)
    db, report = out / "da.sqlite", out / "r.json"

    def hook(target: Path) -> None:
        if target == report:
            report.write_bytes(b"planted")

    monkeypatch.setattr(pipeline, "_before_publish", hook)
    code, _, err = run_main(capsys, "--corpus", corpus, "--db", db, "--report", report)
    assert code == 2
    assert report.read_bytes() == b"planted" and not db.exists()
    assert (out / "da.sqlite.partial").exists() and (out / "r.json.partial").exists()
    assert "da.sqlite.partial" in err and "r.json.partial" in err


def test_case47_no_overwriting_calls_in_pipeline() -> None:
    tree = ast.parse((PKG / "ingest" / "pipeline.py").read_text("utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            assert node.attr not in {"replace", "move", "rename"}, node.attr


# --- case 48 ---------------------------------------------------------------------------------


def test_case48_only_unsupported_files_is_empty(
    corpus_seed0: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    only_md = tmp_path / "md"
    (only_md / "c1" / "misc").mkdir(parents=True)
    (only_md / "c1" / "misc" / "notes.md").write_text("n", "utf-8")
    only_link = tmp_path / "link"
    (only_link / "c1" / "x").mkdir(parents=True)
    os.symlink(tmp_path / "md", only_link / "c1" / "x" / "c1-x-001.txt")
    only_prefix = tmp_path / "prefix"
    (only_prefix / "c1" / "x").mkdir(parents=True)
    (only_prefix / "c1" / "x" / "c2-x-001.txt").write_text("INVOICE\n", "utf-8")
    for i, corpus in enumerate((only_md, only_link, only_prefix)):
        out = out_dir(tmp_path, f"o{i}")
        code, _, err = run_main(capsys, "--corpus", corpus, "--db", out / "da.sqlite")
        assert code == 2 and len(err.strip().splitlines()) == 1
        assert listing(out) == []
    mixed = tmp_path / "mixed"
    (mixed / "c1" / "misc").mkdir(parents=True)
    (mixed / "c1" / "misc" / "notes.md").write_text("n", "utf-8")
    inv = mixed / "c1" / "invoice" / "c1-invoice-001.txt"
    inv.parent.mkdir()
    inv.write_bytes(
        (corpus_seed0 / "corpus" / "c1" / "invoice" / "c1-invoice-001.txt").read_bytes()
    )
    out = out_dir(tmp_path, "mixed_out")
    code, _, _ = run_main(capsys, "--corpus", mixed, "--db", out / "da.sqlite")
    report = load_report(out / REPORT)
    assert code == 6 and report["counts"]["documents"] == 1
    assert [e["reason"] for e in report["errors"]] == ["unsupported"]


# --- case 50 ---------------------------------------------------------------------------------


@pytest.mark.parametrize("suffix", [".partial-journal", ".partial-wal", ".partial-shm"])
def test_case50_sidecar_leftovers(
    suffix: str, corpus_seed0: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    corpus = hand_corpus(corpus_seed0, tmp_path / "corpus")
    out = out_dir(tmp_path)
    left = out / ("da.sqlite" + suffix)
    left.write_bytes(b"sidecar")
    code, _, err = run_main(capsys, "--corpus", corpus, "--db", out / "da.sqlite")
    assert code == 2 and left.name in err and left.read_bytes() == b"sidecar"
    assert listing(out) == [left.name]


def test_case50_two_leftovers_are_both_named(
    corpus_seed0: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    corpus = hand_corpus(corpus_seed0, tmp_path / "corpus")
    out = out_dir(tmp_path)
    (out / "da.sqlite.partial").write_bytes(b"a")
    (out / "da.sqlite.partial-journal").write_bytes(b"b")
    code, _, err = run_main(capsys, "--corpus", corpus, "--db", out / "da.sqlite")
    assert code == 2 and "da.sqlite.partial," in err and "da.sqlite.partial-journal" in err


# --- case 51 ---------------------------------------------------------------------------------


def test_case51_report_before_db(
    corpus_seed0: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    corpus = hand_corpus(corpus_seed0, tmp_path / "corpus")
    out = out_dir(tmp_path)
    db, report = out / "da.sqlite", out / "r.json"
    seen: list[str] = []

    def hook(target: Path) -> None:
        if target == db:
            json.loads(report.read_text("utf-8"))
            seen.append("db")
        else:
            assert target == report and not db.exists()
            seen.append("report")

    monkeypatch.setattr(pipeline, "_before_publish", hook)
    run_main(capsys, "--corpus", corpus, "--db", db, "--report", report)
    assert seen == ["report", "db"]
    assert listing(out) == ["da.sqlite", "r.json"]


# --- case 52 ---------------------------------------------------------------------------------


def test_case52a_failed_publish_leaves_no_orphan_report(
    corpus_seed0: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    corpus = hand_corpus(corpus_seed0, tmp_path / "corpus")
    out = out_dir(tmp_path)
    db, report = out / "da.sqlite", out / "r.json"

    def hook(target: Path) -> None:
        if target == db:
            raise OSError("disk")

    monkeypatch.setattr(pipeline, "_before_publish", hook)
    with pytest.raises(OSError, match="disk"):
        pipeline.main(["--corpus", str(corpus), "--db", str(db), "--report", str(report)])
    assert listing(out) == []


def test_case52b_unlink_of_db_temp_fails_after_publish(
    corpus_seed0: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    corpus = hand_corpus(corpus_seed0, tmp_path / "corpus")
    out = out_dir(tmp_path)
    db, report = out / "da.sqlite", out / "r.json"
    real_unlink = os.unlink

    def fake_unlink(path: Any, *a: Any, **k: Any) -> None:
        if Path(path) == out / "da.sqlite.partial":
            raise OSError("cannot unlink")
        real_unlink(path, *a, **k)

    monkeypatch.setattr(os, "unlink", fake_unlink)
    with pytest.raises(OSError, match=r"da\.sqlite\.partial"):
        pipeline.main(["--corpus", str(corpus), "--db", str(db), "--report", str(report)])
    monkeypatch.undo()
    assert db.exists() and report.exists()
    stores.Stores(db)
    assert (out / "da.sqlite.partial").exists()
    out2 = out_dir(tmp_path, "again")
    del out2
    code, _, err = run_main(
        capsys,
        "--corpus",
        corpus,
        "--db",
        out / "second.sqlite",
        "--report",
        out / "da.sqlite.partial",
    )
    assert code == 2 and "da.sqlite.partial" in err
    code, _, err = run_main(capsys, "--corpus", corpus, "--db", db)
    assert code == 2 and "da.sqlite.partial" in err


def test_case52c_failure_before_publishing(
    corpus_seed0: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    corpus = hand_corpus(corpus_seed0, tmp_path / "corpus")
    out = out_dir(tmp_path)
    use_gateway(monkeypatch, StubGateway(RuntimeError("boom")))
    with pytest.raises(RuntimeError):
        pipeline.main(
            [
                "--corpus",
                str(corpus),
                "--db",
                str(out / "da.sqlite"),
                "--report",
                str(out / "r.json"),
            ]
        )
    assert listing(out) == []
