"""Slice 2, Step 4: the classify and extract stage gates (47 collected from 41 numbered cases).

`run.py` is loaded by path (the same unique name the clause tests use). Every run is a dry run on
the fake gateway; stores are copies under pytest's tmp_path, so nothing outside it is written.
"""

from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import io
import json
import shutil
import sqlite3
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from document_assistant.gateway import FakeGateway, ScriptExhausted
from document_assistant.ingest.classify import classify, classify_by_rules
from document_assistant.ingest.extract import FieldValue, extract_fields

pytest_plugins = ["da_shared_fixtures"]
pytestmark = pytest.mark.usefixtures("_offline")

DA_ROOT = Path(__file__).resolve().parents[1]
EVALS = DA_ROOT / "evals"
GATES = EVALS / "gates"
CLASSIFY = ["--stage", "classify", "--dry-run"]
EXTRACT = ["--stage", "extract", "--dry-run"]
CLAUSE = ["--stage", "clause_quote", "--dry-run"]
GATE_KEYS = {
    "classify": {
        "stage",
        "classification_macro_f1_min",
        "misclassified_wrong_type_max",
        "pool_documents",
        "pool_stripped_title",
        "source",
        "gold_sha256",
        "comment",
    },
    "extract": {
        "stage",
        "field_exact_invoice_min",
        "field_exact_receipt_min",
        "guessed_wrong_max",
        "expected_low_not_low_max",
        "low_confidence_on_clean_max",
        "pool_invoices",
        "pool_receipts",
        "mutations",
        "source",
        "gold_sha256",
        "comment",
    },
    "fields_compare": {
        "stage",
        "claim_accuracy_min",
        "abstention_correct_min",
        "answered_wrong_max",
        "foreign_company_claims_max",
        "pool_answerable",
        "pool_abstain",
        "source",
        "gold_sha256",
        "comment",
    },
}
MUTATION_NAMES = [
    "total_plus_one_cent",
    "issue_date_invalid",
    "due_before_issue",
    "comma_price",
    "missing_supplier",
    "foreign_label",
    "currency_usd",
]


def _load(name: str, filename: str) -> ModuleType:
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, EVALS / filename)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(name, None)
        raise
    return module


def rn() -> ModuleType:
    _load("da_evals_scorecard", "scorecard.py")
    return _load("da_evals_run", "run.py")


def stage_mod() -> ModuleType:
    rn()
    return _load("da_evals_extract_stage", "extract_stage.py")


class Ran:
    def __init__(self, code: int, out: str, err: str, outcome: Any) -> None:
        self.code, self.out, self.err, self.outcome = code, out, err, outcome


def run(
    capsys: pytest.CaptureFixture[str], argv: list[str], corpus: Path, db: Path, **kw: Any
) -> Ran:
    r = rn()
    capsys.readouterr()
    stream = io.StringIO()
    kw.setdefault("prebuilt", (db, corpus / "gold"))
    code = r.main(argv, stdout=stream, **kw)
    return Ran(code, stream.getvalue(), capsys.readouterr().err, r.LAST_OUTCOME)


def store_copy(ingested: Any, tmp_path: Path) -> Path:
    db = tmp_path / "copy.sqlite"
    shutil.copyfile(ingested.db, db)
    return db


def gold_rows(corpus: Path) -> list[dict[str, Any]]:
    return json.loads((corpus / "gold" / "documents.json").read_text("utf-8"))


def corrupt_receipt_totals(db: Path, count: int) -> None:
    con = sqlite3.connect(db)
    try:
        ids = con.execute(
            "SELECT f.company, f.doc_id FROM fields f JOIN documents d "
            "ON d.company = f.company AND d.doc_id = f.doc_id "
            "WHERE d.type = 'receipt' AND f.name = 'total_minor' ORDER BY f.doc_id LIMIT ?",
            (count,),
        ).fetchall()
        assert len(ids) == count
        for company, doc_id in ids:
            con.execute(
                "UPDATE fields SET value = value || '7' "
                "WHERE company = ? AND doc_id = ? AND name = 'total_minor'",
                (company, doc_id),
            )
        con.commit()
    finally:
        con.close()


def low_invoice_numbers(db: Path, count: int) -> None:
    con = sqlite3.connect(db)
    try:
        ids = con.execute(
            "SELECT f.company, f.doc_id FROM fields f JOIN documents d "
            "ON d.company = f.company AND d.doc_id = f.doc_id "
            "WHERE d.type = 'invoice' AND f.name = 'invoice_number' ORDER BY f.doc_id LIMIT ?",
            (count,),
        ).fetchall()
        assert len(ids) == count
        for company, doc_id in ids:
            con.execute(
                "UPDATE fields SET value = NULL, confidence = 0.0, low_confidence = 1 "
                "WHERE company = ? AND doc_id = ? AND name = 'invoice_number'",
                (company, doc_id),
            )
        con.commit()
    finally:
        con.close()


# --- classify (cases 1 to 4, 36, 37, 41) ---------------------------------------------------------


def test_case01_classify_clean(
    corpus_seed0: Path, ingested_seed0: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    ran = run(capsys, CLASSIFY, corpus_seed0, ingested_seed0.db)
    assert ran.code == 0, ran.err
    lines = ran.out.splitlines()
    assert lines[0] == "DATA: SYNTHETIC"
    assert "stage: classify" in lines and "gate: PASS" in lines
    assert sum(1 for line in lines if line.startswith("PLUMBING GATE (model: fake)")) == 1


def test_case02_classify_never_calls_the_gateway(
    corpus_seed0: Path, ingested_seed0: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    gateway = FakeGateway([])
    ran = run(capsys, CLASSIFY, corpus_seed0, ingested_seed0.db, stage_fns={"gateway": gateway})
    assert ran.code == 0
    assert gateway.calls == []


def test_case03_macro_f1_unmet(
    corpus_seed0: Path, ingested_seed0: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    def no_invoices(text: str, suffix: str) -> str | None:
        result = classify_by_rules(text, suffix)
        return None if result == "invoice" else result

    ran = run(
        capsys, CLASSIFY, corpus_seed0, ingested_seed0.db, stage_fns={"classify_fn": no_invoices}
    )
    assert ran.code == 1
    assert ran.outcome.unmet == ["classification_macro_f1"]
    assert ran.outcome.extra["figures"]["classification_macro_f1"] == pytest.approx(0.75)


def test_case04_one_stripped_title_misplaced(
    corpus_seed0: Path, ingested_seed0: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    flipped: list[int] = []

    def one_wrong(text: str, suffix: str) -> str | None:
        result = classify_by_rules(text, suffix)
        if result is None and not flipped:
            flipped.append(1)
            return "receipt"
        return result

    ran = run(
        capsys, CLASSIFY, corpus_seed0, ingested_seed0.db, stage_fns={"classify_fn": one_wrong}
    )
    assert ran.code == 1
    assert ran.outcome.unmet == ["misclassified_wrong_type"]


def test_case36_classify_reaches_the_gateway_raises(
    corpus_seed0: Path, ingested_seed0: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    gateway = FakeGateway([])

    def via_gateway(text: str, suffix: str) -> str | None:
        return classify(text, suffix, gateway).doc_type

    ran = run(
        capsys,
        CLASSIFY,
        corpus_seed0,
        ingested_seed0.db,
        stage_fns={"classify_fn": via_gateway, "gateway": gateway},
    )
    assert (ran.code, ran.out) == (2, "")
    assert ran.err.strip() == "cannot run: unexpected gateway call"


def test_case37_classify_measurement(
    corpus_seed0: Path, ingested_seed0: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    ran = run(capsys, CLASSIFY, corpus_seed0, ingested_seed0.db)
    figures = ran.outcome.extra["figures"]
    assert figures["classification_macro_f1"] == 1.0 and figures["pool_documents"] == 300
    assert figures["stripped_unplaced"] == 120 and figures["pool_stripped_title"] == 120
    assert figures["misclassified_wrong_type"] == 0
    assert "classification_macro_f1: 1.0000 [300/300]" in ran.out


def test_case41_swallowed_gateway_call_is_cannot_run(
    corpus_seed0: Path, ingested_seed0: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    gateway = FakeGateway([])

    def swallowing(text: str, suffix: str) -> str | None:
        with contextlib.suppress(ScriptExhausted):
            gateway.complete([{"role": "user", "content": text}])
        return classify_by_rules(text, suffix)

    ran = run(
        capsys,
        CLASSIFY,
        corpus_seed0,
        ingested_seed0.db,
        stage_fns={"classify_fn": swallowing, "gateway": gateway},
    )
    assert (ran.code, ran.out) == (2, "")
    assert ran.err.strip() == "cannot run: unexpected gateway call"
    assert gateway.calls


# --- extract (cases 5 to 18) -------------------------------------------------------------------


def test_case05_extract_clean(
    corpus_seed0: Path, ingested_seed0: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    ran = run(capsys, EXTRACT, corpus_seed0, ingested_seed0.db)
    assert ran.code == 0, ran.err
    assert "field_exact_invoice: 1.0000 [720/720]" in ran.out
    assert "field_exact_receipt: 1.0000 [600/600]" in ran.out


def test_case06_one_receipt_amount_corrupted(
    corpus_seed0: Path, ingested_seed0: Any, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    db = store_copy(ingested_seed0, tmp_path)
    corrupt_receipt_totals(db, 1)
    ran = run(capsys, EXTRACT, corpus_seed0, db)
    assert ran.code == 1
    assert ran.outcome.unmet == ["guessed_wrong"]
    assert "field_exact_receipt: 0.9983 [599/600]" in ran.out


def test_case07_many_receipts_corrupted(
    corpus_seed0: Path, ingested_seed0: Any, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    db = store_copy(ingested_seed0, tmp_path)
    corrupt_receipt_totals(db, 22)
    ran = run(capsys, EXTRACT, corpus_seed0, db)
    assert ran.code == 1
    assert ran.outcome.unmet == ["field_exact_receipt", "guessed_wrong"]
    assert "field_exact_receipt: 0.9633 [578/600]" in ran.out


def test_case08_honest_low_costs_exactness_not_guesses(
    corpus_seed0: Path, ingested_seed0: Any, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    db = store_copy(ingested_seed0, tmp_path)
    low_invoice_numbers(db, 30)
    ran = run(capsys, EXTRACT, corpus_seed0, db)
    assert ran.code == 1
    assert ran.outcome.unmet == ["field_exact_invoice"]
    assert "field_exact_invoice: 0.9583 [690/720]" in ran.out
    assert ran.outcome.extra["figures"]["guessed_wrong"] == 0


def _flip_expected_low(name: str, corpus: Path) -> Callable[[str, str], list[FieldValue]]:
    """An extractor that, on this mutation's text only, reports the expected-low fields non-low."""
    m = stage_mod()
    mutate, expected = m.MUTATIONS[name]
    mutated = {
        mutate(m.read_text(corpus, row)) for row in gold_rows(corpus) if row["type"] == "invoice"
    }

    def extract(doc_type: str, text: str) -> list[FieldValue]:
        fields = extract_fields(doc_type, text)
        if text not in mutated:
            return fields
        out = []
        for f in fields:
            if f.name in expected and f.low_confidence:
                f = FieldValue(f.name, "x", f.raw, 0.99, False, f.extractor_version)
            out.append(f)
        return out

    return extract


@pytest.mark.parametrize("name", MUTATION_NAMES)
def test_case09_to_15_each_mutation_must_come_back_low(
    name: str,
    corpus_seed0: Path,
    ingested_seed0: Any,
    capsys: pytest.CaptureFixture[str],
) -> None:
    ran = run(
        capsys,
        EXTRACT,
        corpus_seed0,
        ingested_seed0.db,
        stage_fns={"extract_fn": _flip_expected_low(name, corpus_seed0)},
    )
    assert ran.code == 1
    assert ran.outcome.unmet == ["expected_low_not_low"]
    counts = ran.outcome.extra["figures"]["not_low_by_mutation"]
    assert counts[name] > 0 and sum(v for k, v in counts.items() if k != name) == 0


def test_case16_one_clean_field_low(
    corpus_seed0: Path, ingested_seed0: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[int] = []

    def one_low(doc_type: str, text: str) -> list[FieldValue]:
        fields = extract_fields(doc_type, text)
        if doc_type == "invoice" and not seen and fields and not fields[0].low_confidence:
            seen.append(1)
            f = fields[0]
            fields = [FieldValue(f.name, None, f.raw, 0.3, True, f.extractor_version), *fields[1:]]
        return fields

    ran = run(capsys, EXTRACT, corpus_seed0, ingested_seed0.db, stage_fns={"extract_fn": one_low})
    assert ran.code == 1
    assert ran.outcome.unmet == ["low_confidence_on_clean"]
    assert ran.outcome.extra["figures"]["low_confidence_on_clean"] == 1


def test_case17_each_unmet_name_on_its_own_line(
    corpus_seed0: Path, ingested_seed0: Any, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    db = store_copy(ingested_seed0, tmp_path)
    corrupt_receipt_totals(db, 22)
    ran = run(capsys, EXTRACT, corpus_seed0, db)
    lines = ran.out.splitlines()
    assert "unmet: field_exact_receipt" in lines and "unmet: guessed_wrong" in lines
    assert "gate: FAIL" in lines


def test_case18_no_traceback_on_exit_0_or_1(
    corpus_seed0: Path, ingested_seed0: Any, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    db = store_copy(ingested_seed0, tmp_path)
    corrupt_receipt_totals(db, 1)
    for path in (ingested_seed0.db, db):
        ran = run(capsys, EXTRACT, corpus_seed0, path)
        assert ran.code in (0, 1)
        assert "Traceback" not in ran.err + ran.out and ran.err == ""


# --- cannot-run rows on the extract stage (cases 19 to 26) --------------------------------------


@pytest.fixture
def scratch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "tmpdir"
    path.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(path))
    return path


def refused(ran: Ran, expected: str) -> None:
    assert ran.code == 2
    assert ran.out == ""
    assert ran.err.strip() == expected, ran.err


def copying_generator(corpus: Path, drop: str | None = None) -> Callable[[Path], int]:
    def generate(out_dir: Path) -> int:
        shutil.copytree(corpus, out_dir)
        if drop is not None:
            (out_dir / "gold" / drop).unlink()
        return 0

    return generate


def repinned_gate(tmp_path: Path, stage: str, gold_text: str) -> Path:
    gate = json.loads((GATES / f"{stage}.json").read_text("utf-8"))
    gate["gold_sha256"]["documents.json"] = hashlib.sha256(gold_text.encode()).hexdigest()
    path = tmp_path / f"{stage}-gate.json"
    path.write_text(json.dumps(gate), "utf-8")
    return path


def test_case19_no_dry_run(capsys: pytest.CaptureFixture[str]) -> None:
    capsys.readouterr()
    stream = io.StringIO()
    code = rn().main(["--stage", "extract"], stdout=stream)
    assert (code, stream.getvalue()) == (2, "")
    assert capsys.readouterr().err.strip() == "live mode is not built"


def test_case20_live_cap_not_zero(
    corpus_seed0: Path,
    ingested_seed0: Any,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from document_assistant.config import SHIPPED_CONFIG, load_config

    r = rn()
    patched = load_config({**SHIPPED_CONFIG, "live_cap_usd": 0.5})
    monkeypatch.setattr(r, "load_config", lambda *a, **k: patched)
    refused(
        run(capsys, EXTRACT, corpus_seed0, ingested_seed0.db),
        "cannot run: live_cap_usd is not 0",
    )


def test_case21_gate_unreadable(
    corpus_seed0: Path, ingested_seed0: Any, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    bad = tmp_path / "bad.json"
    bad.write_text("{oops", "utf-8")
    for path in (bad, tmp_path / "none.json"):
        ran = run(
            capsys,
            EXTRACT,
            corpus_seed0,
            ingested_seed0.db,
            stage_gate_paths={"extract": path},
        )
        refused(ran, "cannot run: gate unreadable")


def test_case22_generator_failure(capsys: pytest.CaptureFixture[str], scratch: Path) -> None:
    capsys.readouterr()
    stream = io.StringIO()
    code = rn().main(EXTRACT, stdout=stream, generator=lambda out: 3)
    assert (code, stream.getvalue()) == (2, "")
    assert capsys.readouterr().err.strip() == "cannot run: generator failed (exit 3)"
    assert list(scratch.iterdir()) == []


def test_case23_ingest_failure(
    corpus_seed0: Path, capsys: pytest.CaptureFixture[str], scratch: Path
) -> None:
    capsys.readouterr()
    stream = io.StringIO()
    code = rn().main(
        EXTRACT,
        stdout=stream,
        generator=copying_generator(corpus_seed0),
        ingest=lambda corpus_dir, db: 5,
    )
    assert (code, stream.getvalue()) == (2, "")
    assert capsys.readouterr().err.strip() == "cannot run: ingest failed (exit 5)"
    assert list(scratch.iterdir()) == []


def test_case24_gold_file_missing(
    corpus_seed0: Path, capsys: pytest.CaptureFixture[str], scratch: Path
) -> None:
    capsys.readouterr()
    stream = io.StringIO()
    code = rn().main(
        EXTRACT,
        stdout=stream,
        generator=copying_generator(corpus_seed0, drop="documents.json"),
        ingest=lambda corpus_dir, db: 0,
    )
    assert (code, stream.getvalue()) == (2, "")
    assert capsys.readouterr().err.strip() == "cannot run: gold file missing: documents.json"


def test_case25_gold_pin_mismatch(
    corpus_seed0: Path, ingested_seed0: Any, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    gold = tmp_path / "gold"
    gold.mkdir()
    (gold / "documents.json").write_bytes(
        (corpus_seed0 / "gold" / "documents.json").read_bytes() + b"\n"
    )
    ran = run(capsys, EXTRACT, corpus_seed0, ingested_seed0.db, prebuilt=(ingested_seed0.db, gold))
    refused(ran, "cannot run: gold pin mismatch: documents.json")


def test_case26_pool_mismatch(
    corpus_seed0: Path, ingested_seed0: Any, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    rows = gold_rows(corpus_seed0)
    del rows[next(i for i, d in enumerate(rows) if d["type"] == "receipt")]
    text = json.dumps(rows)
    gold = tmp_path / "gold"
    gold.mkdir()
    (gold / "documents.json").write_text(text, "utf-8")
    gate = repinned_gate(tmp_path, "extract", text)
    ran = run(
        capsys,
        EXTRACT,
        corpus_seed0,
        ingested_seed0.db,
        prebuilt=(ingested_seed0.db, gold),
        stage_gate_paths={"extract": gate},
    )
    refused(ran, "cannot run: pool mismatch")


# --- gate files (cases 27 to 30, 32, 35, 38 to 40) -------------------------------------------


def test_case27_classify_gate_missing(
    corpus_seed0: Path, ingested_seed0: Any, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    ran = run(
        capsys,
        CLASSIFY,
        corpus_seed0,
        ingested_seed0.db,
        stage_gate_paths={"classify": tmp_path / "missing.json"},
    )
    refused(ran, "cannot run: gate unreadable")


@pytest.mark.parametrize("stage", ["classify", "extract", "fields_compare"])
def test_case28_to_30_threshold_key_deleted(
    stage: str,
    corpus_seed0: Path,
    ingested_seed0: Any,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    gate = json.loads((GATES / f"{stage}.json").read_text("utf-8"))
    victim = next(k for k in gate if k.endswith(("_min", "_max")))
    del gate[victim]
    path = tmp_path / "gate.json"
    path.write_text(json.dumps(gate), "utf-8")
    ran = run(
        capsys,
        ["--stage", stage, "--dry-run"],
        corpus_seed0,
        ingested_seed0.db,
        stage_gate_paths={stage: path},
    )
    refused(ran, "cannot run: gate unreadable")


def test_case31_clause_quote_unchanged(
    corpus_seed0: Path, ingested_seed0: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    first = run(capsys, CLAUSE, corpus_seed0, ingested_seed0.db)
    second = run(capsys, CLAUSE, corpus_seed0, ingested_seed0.db)
    assert first.code == second.code == 0 and first.out == second.out
    assert first.out.startswith("DATA: SYNTHETIC\nseed: 0\n")
    assert "stage: clause_quote" in first.out and "stage: extract" not in first.out


def test_case32_unknown_stage_is_argparse_exit_2() -> None:
    with pytest.raises(SystemExit) as info:
        rn().main(["--stage", "nope", "--dry-run"])
    assert info.value.code == 2


def test_case33_stage_modules_do_not_import_tests() -> None:
    for name in ("stage_gate.py", "extract_stage.py"):
        source = (EVALS / name).read_text("utf-8")
        for line in source.splitlines():
            stripped = line.strip()
            if stripped.startswith(("import ", "from ")):
                assert "tests" not in stripped.split(), (name, stripped)
                assert not stripped.startswith(("from tests", "import tests")), (name, stripped)
    for path in (DA_ROOT / "src").rglob("*.py"):
        text = path.read_text("utf-8")
        assert "import evals" not in text and "from evals" not in text, path


def test_case34_card_round_trips(
    corpus_seed0: Path, ingested_seed0: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    gate_mod = _load("da_evals_stage_gate", "stage_gate.py")
    ran = run(capsys, EXTRACT, corpus_seed0, ingested_seed0.db)
    parsed = gate_mod.parse_stage_card(ran.out)
    assert parsed["banner"] == "DATA: SYNTHETIC"
    assert parsed["stage"] == "extract" and parsed["gate"] == "PASS" and parsed["unmet"] == []
    assert parsed["metrics"]["field_exact_invoice"] == 1.0
    assert parsed["metrics"]["guessed_wrong"] == 0
    assert parsed["plumbing"] == gate_mod.STAGE_PLUMBING_LINE


def test_case35_gate_key_sets_and_pin() -> None:
    clause = json.loads((GATES / "clause_quote.json").read_text("utf-8"))
    for stage, keys in GATE_KEYS.items():
        gate = json.loads((GATES / f"{stage}.json").read_text("utf-8"))
        assert set(gate) == keys, stage
        assert gate["stage"] == stage
        assert gate["gold_sha256"]["documents.json"] == clause["gold_sha256"]["documents.json"]
        assert set(gate["gold_sha256"]) == {"documents.json"}


def test_case38_stage_gate_paths_seam(
    corpus_seed0: Path, ingested_seed0: Any, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    gate = json.loads((GATES / "extract.json").read_text("utf-8"))
    gate["field_exact_invoice_min"] = 1.5
    path = tmp_path / "strict.json"
    path.write_text(json.dumps(gate), "utf-8")
    strict = run(
        capsys, EXTRACT, corpus_seed0, ingested_seed0.db, stage_gate_paths={"extract": path}
    )
    assert strict.code == 1 and strict.outcome.unmet == ["field_exact_invoice"]
    bad = tmp_path / "bad.json"
    bad.write_text("{oops", "utf-8")
    clause = run(capsys, CLAUSE, corpus_seed0, ingested_seed0.db, stage_gate_paths={"extract": bad})
    assert clause.code == 0
    loose = run(capsys, EXTRACT, corpus_seed0, ingested_seed0.db)
    assert loose.code == 0


@pytest.mark.parametrize("stage", ["classify", "extract", "fields_compare"])
def test_case39_unknown_key_refused(
    stage: str,
    corpus_seed0: Path,
    ingested_seed0: Any,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    gate = json.loads((GATES / f"{stage}.json").read_text("utf-8"))
    path = tmp_path / "gate.json"
    path.write_text(json.dumps({**gate, "threshold_typo": 1}), "utf-8")
    ran = run(
        capsys,
        ["--stage", stage, "--dry-run"],
        corpus_seed0,
        ingested_seed0.db,
        stage_gate_paths={stage: path},
    )
    refused(ran, "cannot run: gate unreadable")


@pytest.mark.parametrize(
    ("label", "change"),
    [
        ("string", {"mutations": "total_plus_one_cent"}),
        ("empty", {"mutations": []}),
        ("blank_or_duplicate", {"mutations": [*MUTATION_NAMES[:-1], MUTATION_NAMES[0]]}),
        ("missing_one", {"mutations": MUTATION_NAMES[:-1]}),
        ("pin_as_list", {"gold_sha256": ["x"]}),
    ],
)
def test_case40_typed_keys(
    label: str,
    change: dict[str, Any],
    corpus_seed0: Path,
    ingested_seed0: Any,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    gate = {**json.loads((GATES / "extract.json").read_text("utf-8")), **change}
    path = tmp_path / "gate.json"
    path.write_text(json.dumps(gate), "utf-8")
    ran = run(capsys, EXTRACT, corpus_seed0, ingested_seed0.db, stage_gate_paths={"extract": path})
    refused(ran, "cannot run: gate unreadable")
    assert label


# --- review TE-002 / SI-002: the bars themselves are pinned ----------------------------------

PINNED_BARS = {
    "classify.json": {
        "classification_macro_f1_min": 0.95,
        "misclassified_wrong_type_max": 0,
        "pool_documents": 300,
        "pool_stripped_title": 120,
    },
    "extract.json": {
        "field_exact_invoice_min": 0.97,
        "field_exact_receipt_min": 0.97,
        "guessed_wrong_max": 0,
        "expected_low_not_low_max": 0,
        "low_confidence_on_clean_max": 0,
        "pool_invoices": 120,
        "pool_receipts": 120,
    },
    "fields_compare.json": {
        "claim_accuracy_min": 1.0,
        "abstention_correct_min": 1.0,
        "answered_wrong_max": 0,
        "foreign_company_claims_max": 0,
        "pool_answerable": 23,
        "pool_abstain": 9,
    },
}


@pytest.mark.parametrize("name", sorted(PINNED_BARS))
def test_review_te002_gate_bars_do_not_move_silently(name: str) -> None:
    """A loosened bar still prints PASS; moving one has to be a deliberate edit here too."""
    gate = json.loads((GATES / name).read_text("utf-8"))
    numeric = {
        k: v for k, v in gate.items() if isinstance(v, (int, float)) and not isinstance(v, bool)
    }
    assert numeric == PINNED_BARS[name]
