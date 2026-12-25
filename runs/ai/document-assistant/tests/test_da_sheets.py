"""Slice 3, Steps 1 and 2: workbook validation, the DuckDB handle and the sheet tools."""

from __future__ import annotations

import ast
import gc
import json
import os
import shutil
import stat
import sys
from pathlib import Path
from typing import Any

import duckdb
import pytest
from document_assistant import stores, tools
from document_assistant.gateway import FakeGateway
from document_assistant.ingest import pipeline
from document_assistant.ingest.parse import ParseError, check_workbook
from document_assistant.ingest.sheets import (
    SheetsUnreadable,
    parse_workbook,
)
from document_assistant.records import CompanyScope
from document_assistant.stores import (
    ScopedStores,
    SheetsRefused,
    SheetTable,
    Stores,
    StoreWriter,
    build_sheets,
)

pytest_plugins = ["da_shared_fixtures"]
pytestmark = pytest.mark.usefixtures("_offline")

DA_ROOT = Path(__file__).resolve().parents[1]
PKG = DA_ROOT / "src" / "document_assistant"
HEADER = "period,revenue_minor,costs_minor,result_minor"


def wb(*rows: str, header: str = HEADER) -> str:
    return "\n".join([header, *rows]) + "\n"


def good_rows(n: int = 12, start: int = 1) -> list[str]:
    return [f"2024-{m:02d},{1000 * m},{400 * m},{600 * m}" for m in range(start, start + n)]


def table(doc_id: str = "c1-workbook-001", company: str = "c1", rows: list[str] | None = None):
    return parse_workbook(doc_id, company, wb(*(rows if rows is not None else good_rows())))


def why_of(text: str) -> str:
    with pytest.raises(SheetsUnreadable) as info:
        parse_workbook("c1-workbook-001", "c1", text)
    return info.value.why


def gold_rows(corpus: Path, doc_id: str) -> list[dict[str, Any]]:
    docs = json.loads((corpus / "gold" / "documents.json").read_text("utf-8"))
    return next(d for d in docs if d["doc_id"] == doc_id)["fields"]["rows"]


def scoped(db: Path, company: str) -> ScopedStores:
    return Stores(db)._for_scope(CompanyScope(company=company))


@pytest.fixture(scope="module")
def db0(ingested_seed0: Any) -> Path:
    return ingested_seed0.db


# --- Step 1: the validator -------------------------------------------------------------------


def test_case01_parse_workbook_exact_ints(corpus_seed0: Path) -> None:
    path = corpus_seed0 / "corpus" / "c1" / "workbook" / "c1-workbook-001.csv"
    parsed = parse_workbook("c1-workbook-001", "c1", path.read_text("utf-8"))
    expected = gold_rows(corpus_seed0, "c1-workbook-001")
    assert len(parsed.rows) == 12
    assert [(r.period, r.revenue_minor, r.costs_minor, r.result_minor) for r in parsed.rows] == [
        (e["period"], e["revenue_minor"], e["costs_minor"], e["result_minor"]) for e in expected
    ]
    assert all(type(r.revenue_minor) is int for r in parsed.rows)


def test_case02_header_order() -> None:
    bad = wb("2024-01,1,1,0", header="period,costs_minor,revenue_minor,result_minor")
    assert why_of(bad) == "bad_header"


def test_case03_float_amount() -> None:
    assert why_of(wb("2024-01,12.5,1,0")) == "non_integer"


def test_case04_bad_period() -> None:
    assert why_of(wb("2024-13,1,1,0")) == "bad_period"
    assert why_of(wb("2024-00,1,1,0")) == "bad_period"


def test_case05_duplicate_period() -> None:
    assert why_of(wb("2024-01,1,1,0", "2024-01,2,2,0")) == "duplicate_period"


def test_case06_header_only() -> None:
    assert why_of(HEADER + "\n") == "no_rows"


def test_review_cr001_overlong_digit_string_is_refused_not_raised() -> None:
    # Python refuses int() on more than 4300 digits; that must be a refusal, not a ValueError.
    huge = "9" * 5000
    assert why_of(wb(f"2024-01,{huge},0,{huge}")) == "out_of_range"
    with pytest.raises(ParseError):
        check_workbook(wb(f"2024-01,{huge},0,{huge}"))


def test_case07_int64_range(tmp_path: Path) -> None:
    assert why_of(wb(f"2024-01,{2**63},0,{2**63}")) == "out_of_range"
    assert why_of(wb(f"2024-01,-{2**63 + 1},0,-{2**63 + 1}")) == "out_of_range"
    top = parse_workbook("d", "c1", wb(f"2024-01,{2**63 - 1},0,{2**63 - 1}"))
    assert top.rows[0].revenue_minor == 2**63 - 1
    low = parse_workbook("d", "c1", wb(f"2024-01,0,{2**63 - 1},-{2**63 - 1}"))
    assert low.rows[0].result_minor == -(2**63 - 1)
    # revenue -2**63 with zero costs is the int64 minimum, and parses.
    mn = parse_workbook("d", "c1", wb(f"2024-01,-{2**63},0,-{2**63}"))
    assert mn.rows[0].revenue_minor == -(2**63)
    both = build_sheets(
        [top, SheetTable("d2", "c1", mn.rows)], tmp_root=tmp_path
    )  # no DuckDB conversion error from validated input
    assert {r.revenue_minor for r in both.rows("d", "2024-01", "2024-01")} == {2**63 - 1}
    assert {r.revenue_minor for r in both.rows("d2", "2024-01", "2024-01")} == {-(2**63)}


def test_case08_result_mismatch() -> None:
    assert why_of(wb("2024-01,10,4,5")) == "result_mismatch"


def test_case09_non_canonical_forms() -> None:
    cases = [
        ("２０２４-01,1,1,0", "bad_period"),
        ("2024-01,１,1,0", "non_integer"),
        ("2024-01\n,1,1,0", "bad_row"),
        ("2024-01,+5,0,5", "non_integer"),
        ("2024-01,1_000,0,1000", "non_integer"),
        ("2024-01, 12,0,12", "non_integer"),
    ]
    for row, why in cases:
        assert why_of(wb(row)) == why, row
    assert why_of(HEADER + "\n2024-01\n") == "bad_row"  # a row with one cell


def test_case10_check_workbook_is_the_same_validator() -> None:
    for bad in (
        wb("2024-13,1,1,0"),
        wb("2024-01,1,1,0", "2024-01,1,1,0"),
        wb(f"2024-01,{2**63},0,{2**63}"),
        wb("2024-01,10,4,5"),
    ):
        with pytest.raises(ParseError, match=r"^workbook unreadable: "):
            check_workbook(bad)
    check_workbook(wb(*(f"2024-{m:02d},100,50,50" for m in range(1, 13))))
    with pytest.raises(ParseError) as info:
        check_workbook(wb("2024-13,1,1,0"))
    assert str(info.value) == "workbook unreadable: bad_period"


def test_case11_get_workbooks_scope(db0: Path) -> None:
    got = scoped(db0, "c1").get_workbooks()
    assert [w.doc_id for w in got] == [f"c1-workbook-00{i}" for i in range(1, 6)]
    assert all(w.company == "c1" for w in got)
    for company in ("c2", "c3"):
        assert all(w.doc_id.startswith(company) for w in scoped(db0, company).get_workbooks())


def seeded_db(path: Path, docs: list[tuple[str, str, str, str]]) -> Path:
    with StoreWriter(path) as w:
        for company, doc_id, doc_type, raw in docs:
            w.add_document(
                company=company,
                doc_id=doc_id,
                doc_type=doc_type,
                path=f"{company}/{doc_type}/{doc_id}.csv",
                raw_text=raw,
                counterparty=None,
            )
    return path


def test_case12_no_workbook_and_no_rows(tmp_path: Path, db0: Path) -> None:
    db = seeded_db(
        tmp_path / "da.sqlite",
        [
            ("c1", "c1-other-001", "other", "x"),
            ("c2", "c2-workbook-001", "workbook", wb(*good_rows())),
        ],
    )
    assert scoped(db, "c1").get_workbooks() == []
    assert scoped(db, "c9").get_workbooks() == []
    assert scoped(db0, "c9").get_workbooks() == []
    for company in ("c1", "c9"):
        handle = tools.open_sheets(scoped(db, company), tmp_root=tmp_path)
        assert handle.list_tables() == []


def test_case13_mixed_company_refused(tmp_path: Path) -> None:
    with pytest.raises(SheetsRefused) as info:
        build_sheets([table(company="c1"), table("c2-workbook-001", "c2")], tmp_root=tmp_path)
    assert info.value.reason == "mixed_company"
    assert list(tmp_path.iterdir()) == []


@pytest.fixture
def c1_handle(db0: Path, tmp_path: Path):
    handle = tools.open_sheets(scoped(db0, "c1"), tmp_root=tmp_path)
    yield handle


def test_case14_list_tables(c1_handle: Any) -> None:
    tables = c1_handle.list_tables()
    assert [t.doc_id for t in tables] == [f"c1-workbook-00{i}" for i in range(1, 6)]
    assert {(t.row_count, t.first_period, t.last_period) for t in tables} == {
        (12, "2024-01", "2024-12")
    }


def test_case15_rows(c1_handle: Any, corpus_seed0: Path) -> None:
    got = c1_handle.rows("c1-workbook-001", "2024-01", "2024-03")
    expected = gold_rows(corpus_seed0, "c1-workbook-001")[:3]
    assert [r.period for r in got] == ["2024-01", "2024-02", "2024-03"]
    assert [(r.revenue_minor, r.costs_minor, r.result_minor) for r in got] == [
        (e["revenue_minor"], e["costs_minor"], e["result_minor"]) for e in expected
    ]
    assert got[0].revenue_minor == 4092521
    assert got[0].result_minor == -3224955


def raw_run(handle: Any, sql: str, params: list[Any] | None = None) -> Any:
    """Test-only seam: swap the `rows` statement for `sql` and run it through the handle."""
    with pytest.MonkeyPatch.context() as mp:
        mp.setitem(stores._SHEET_STATEMENTS, "rows", sql)
        return handle._run("rows", params or [])


def test_case16_read_only(c1_handle: Any) -> None:
    with pytest.raises(Exception) as info:
        raw_run(c1_handle, "INSERT INTO sheet_rows VALUES ('x','2024-01',1,1,0)")
    assert isinstance(info.value, duckdb.Error)


def test_case17_configuration_locked(c1_handle: Any) -> None:
    with pytest.raises(Exception) as info:
        raw_run(c1_handle, "SET enable_external_access=true")
    assert isinstance(info.value, duckdb.Error)


def test_case18_copy_rejected(c1_handle: Any, tmp_path: Path) -> None:
    target = tmp_path / "out.csv"
    with pytest.raises(Exception) as info:
        raw_run(c1_handle, f"COPY sheet_rows TO '{target}'")
    assert isinstance(info.value, duckdb.Error)
    assert not target.exists()


def test_case19_read_csv_rejected(c1_handle: Any) -> None:
    with pytest.raises(Exception) as info:
        raw_run(c1_handle, "SELECT * FROM read_csv('/etc/hosts')")
    assert isinstance(info.value, duckdb.Error)


def test_case20_no_connection_attribute(c1_handle: Any) -> None:
    for value in vars(c1_handle).values():
        assert not type(value).__module__.startswith("duckdb")
    assert "_run" in vars(c1_handle)


def sheet_dirs(root: Path) -> list[Path]:
    return [p for p in root.iterdir() if p.name.startswith("da-sheets-")]


def test_case21_directory_removed_after_gc(tmp_path: Path) -> None:
    handle = build_sheets([table()], tmp_root=tmp_path)
    assert len(sheet_dirs(tmp_path)) == 1
    del handle
    gc.collect()
    assert sheet_dirs(tmp_path) == []


def test_case22_directory_placement_and_mode(tmp_path: Path) -> None:
    handle = build_sheets([table()], tmp_root=tmp_path)
    (directory,) = sheet_dirs(tmp_path)
    assert directory.parent == tmp_path
    assert directory.name.startswith("da-sheets-")
    assert stat.S_IMODE(directory.stat().st_mode) == 0o700
    assert handle.list_tables()


def test_case23_failed_build_cleans_up(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(stores._SHEET_STATEMENTS, "insert", "INSERT INTO nowhere VALUES (?)")
    with pytest.raises(SheetsRefused) as info:
        build_sheets([table()], tmp_root=tmp_path)
    assert info.value.reason == "build_failed"
    assert sheet_dirs(tmp_path) == []
    monkeypatch.undo()

    real = dict(stores._SHEET_STATEMENTS)

    class Boom(dict):
        def __getitem__(self, key: str) -> str:
            if key == "insert":
                raise KeyboardInterrupt
            return real[key]

    monkeypatch.setattr(stores, "_SHEET_STATEMENTS", Boom(real))
    with pytest.raises(KeyboardInterrupt):
        build_sheets([table()], tmp_root=tmp_path)
    assert sheet_dirs(tmp_path) == []


def test_case24_duckdb_unavailable(tmp_path: Path) -> None:
    import subprocess

    script = (
        "import sys; sys.modules['duckdb'] = None\n"
        "from pathlib import Path\n"
        "import document_assistant.stores as stores\n"
        "from document_assistant.records import CompanyScope\n"
        "from document_assistant.ingest.sheets import parse_workbook\n"
        f"root = Path({str(tmp_path)!r})\n"
        "with stores.StoreWriter(root / 'da.sqlite') as w:\n"
        "    w.add_document(company='c1', doc_id='c1-other-001', doc_type='other',\n"
        "        path='c1/other/c1-other-001.txt', raw_text='x', counterparty=None)\n"
        "h = stores.Stores(root / 'da.sqlite')._for_scope(CompanyScope(company='c1'))\n"
        "assert h.count_documents() == 1 and h.list_contracts() == []\n"
        "assert h.counterparties() == [] and h.count_chunks() == 0\n"
        "assert h.search_chunks('anything', 3) == []\n"
        "assert h.get_contract_chunks('c1-contract-001') == []\n"
        f"text = {wb(*good_rows())!r}\n"
        "try:\n"
        "    stores.build_sheets([parse_workbook('d', 'c1', text)], tmp_root=root)\n"
        "except stores.SheetsRefused as exc:\n"
        "    assert exc.reason == 'duckdb_unavailable'\n"
        "else:\n"
        "    raise SystemExit('no refusal')\n"
        "assert not [p for p in root.iterdir() if p.name.startswith('da-sheets-')]\n"
    )
    env = {**os.environ, "PYTHONPATH": str(DA_ROOT / "src")}
    done = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, env=env, check=False
    )
    assert done.returncode == 0, done.stderr


def test_case25_malformed_workbook_refuses_the_company(db0: Path, tmp_path: Path) -> None:
    import sqlite3

    copy = tmp_path / "copy.sqlite"
    shutil.copy(db0, copy)
    with sqlite3.connect(copy) as conn:
        raw = conn.execute(
            "SELECT raw_text FROM documents WHERE doc_id = 'c1-workbook-002'"
        ).fetchone()[0]
        conn.execute(
            "UPDATE documents SET raw_text = ? WHERE doc_id = 'c1-workbook-002'",
            (raw.replace("2024-02", "2024-13", 1),),
        )
    root = tmp_path / "root"
    root.mkdir()
    with pytest.raises(SheetsUnreadable) as info:
        tools.open_sheets(scoped(copy, "c1"), tmp_root=root)
    assert info.value.doc_id == "c1-workbook-002"
    assert info.value.why == "bad_period"
    assert str(info.value).endswith("re-ingest the corpus with the current ingest")
    assert list(root.iterdir()) == []
    assert tools.open_sheets(scoped(copy, "c2"), tmp_root=root).list_tables()


def _stmt_dict() -> ast.Dict:
    tree = ast.parse((PKG / "stores.py").read_text("utf-8"))
    for node in tree.body:
        if (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.target.id == "_SHEET_STATEMENTS"
        ):
            assert isinstance(node.value, ast.Dict)
            return node.value
    raise AssertionError("no _SHEET_STATEMENTS")


def _literal(node: ast.expr) -> str:
    """The value if `node` is a plain string literal (adjacent literals fold at parse)."""
    assert isinstance(node, ast.Constant), ast.dump(node)[:60]
    assert isinstance(node.value, str)
    return node.value


def test_case26_sheet_statements_are_plain_literals() -> None:
    node = _stmt_dict()
    keys = [_literal(k) for k in node.keys if k is not None]
    assert keys == ["create", "insert", "list_tables", "rows"]
    values = {k: _literal(v) for k, v in zip(keys, node.values, strict=True)}
    assert {k: v.count("?") for k, v in values.items()} == {
        "create": 0,
        "insert": 5,
        "list_tables": 0,
        "rows": 3,
    }
    for name in ("list_tables", "rows"):
        for word in ("INSERT", "CREATE", "DROP", "COPY", "ATTACH"):
            assert word not in values[name].upper().split()
    assert "%" not in "".join(values.values())
    assert set(stores._SHEET_STATEMENTS) == set(keys)


def test_case27_only_tools_builds_sheets() -> None:
    callers: set[str] = set()
    for path in PKG.rglob("*.py"):
        tree = ast.parse(path.read_text("utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                fn = node.func
                name = fn.id if isinstance(fn, ast.Name) else getattr(fn, "attr", "")
                if name == "build_sheets":
                    callers.add(path.name)
    assert callers == {"tools.py"}


def test_case28_get_workbooks_signature() -> None:
    import inspect

    assert list(inspect.signature(ScopedStores.get_workbooks).parameters) == ["self"]
    public = {n for n in dir(ScopedStores) if not n.startswith("_")}
    assert "get_workbooks" in public
    assert len(public) == 9


def test_case29_validator_is_pure() -> None:
    tree = ast.parse((PKG / "ingest" / "sheets.py").read_text("utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported |= {a.name.split(".")[0] for a in node.names}
        if isinstance(node, ast.ImportFrom):
            imported.add((node.module or "").split(".")[0])
    assert not imported & {"sqlite3", "duckdb", "os", "csv"}


def _case29a_direct() -> None:
    assert why_of(wb('"2024-01",1,1,0')) == "bad_period"
    assert why_of(wb('2024-01,"1",1,0')) == "non_integer"
    assert (
        why_of(wb("2024-01,1,1,0", header='"period",revenue_minor,costs_minor,result_minor'))
        == "bad_header"
    )
    crlf = "\r\n".join([HEADER, *good_rows()]) + "\r\n"
    assert why_of(crlf) == "bad_header"
    assert why_of(HEADER + "\n2024-01,1,1,0\r\n") == "non_integer"
    assert len(parse_workbook("d", "c1", wb(*good_rows()) + "\n\n").rows) == 12
    assert why_of(wb("2024-01,1,1,0", "", "2024-02,1,1,0")) == "bad_row"


def _corpus_copy(corpus_seed0: Path, tmp_path: Path) -> Path:
    dest = tmp_path / "corpus_copy"
    shutil.copytree(corpus_seed0 / "corpus", dest)
    return dest


def test_case29a_quoting_line_endings_and_ingest(corpus_seed0: Path, tmp_path: Path) -> None:
    _case29a_direct()
    corpus = _corpus_copy(corpus_seed0, tmp_path)
    folder = corpus / "c1" / "workbook"
    base = (folder / "c1-workbook-001.csv").read_bytes()
    (folder / "c1-workbook-101.csv").write_bytes(base.replace(b"\n", b"\r\n"))
    (folder / "c1-workbook-102.csv").write_bytes(b"\xef\xbb\xbf" + base)
    (folder / "c1-workbook-103.csv").write_bytes((HEADER + "\n2024-01,1,1,0\r\r\n").encode())
    report_path = tmp_path / "report.json"
    report = pipeline.run_ingest(
        corpus, tmp_path / "da.sqlite", gateway=FakeGateway([]), report_path=report_path
    )
    stored = {w.doc_id for w in scoped(tmp_path / "da.sqlite", "c1").get_workbooks()}
    assert {"c1-workbook-101", "c1-workbook-102"} <= stored
    assert "c1-workbook-103" not in stored
    errors = {e.path: e.detail for e in report.errors}
    assert (
        errors["c1/workbook/c1-workbook-103.csv"] == "ParseError: workbook unreadable: non_integer"
    )


LEGACY_PERIOD = __import__("re").compile(r"^\d{4}-\d{2}$")


def _legacy_check_workbook(text: str) -> None:
    lines = text.rstrip("\n").split("\n")
    if lines[0] != HEADER:
        raise ParseError("wrong workbook header")
    if len(lines) < 2:
        raise ParseError("workbook has no data row")
    for line in lines[1:]:
        cells = line.split(",")
        if len(cells) != 4 or not LEGACY_PERIOD.match(cells[0]):
            raise ParseError(f"bad workbook row: {line!r}")
        try:
            for cell in cells[1:]:
                int(cell)
        except ValueError as exc:
            raise ParseError(f"non-integer cell in row: {line!r}") from exc


def test_case29b_only_refuses_more() -> None:
    inputs = [
        wb(*good_rows()),
        wb("2024-01,1,1,0"),
        wb("2024-01,12.5,1,0"),
        wb("2024-13,1,1,0"),
        wb("2024-01,1,1,0", "2024-01,1,1,0"),
        HEADER + "\n",
        wb(f"2024-01,{2**63},0,{2**63}"),
        wb("2024-01,10,4,5"),
        wb("2024-01,+5,0,5"),
        wb("2024-01,1_000,0,1000"),
        wb("2024-01, 12,0,12"),
        wb("２０２４-01,1,1,0"),
        wb("2024-01,１,0,１"),
        wb('"2024-01",1,1,0'),
        wb('2024-01,"1",1,0'),
        "\r\n".join([HEADER, *good_rows()]) + "\r\n",
        HEADER + "\n2024-01,1,1,0\r\n",
        wb(*good_rows()) + "\n\n",
        wb("2024-01,1,1,0", "", "2024-02,1,1,0"),
        wb("2024-01,1,1"),
        wb("2024-01,1,two,3"),
        "period,revenue,costs,result\n2024-01,1,2,3\n",
        wb("2024-00,1,1,0"),
        wb("2024-1,1,1,0"),
        wb("2024-01,-5,-5,0"),
        wb("2024-01,0,0,0"),
        wb("2024-01,1,1,0,9"),
        wb(f"2024-01,-{2**63},0,-{2**63}"),
        wb("2024-01,1,1,0", "2024-02,x,1,0"),
        wb("2024-01,1,1,-0"),
    ]
    differ: list[str] = []
    for text in inputs:
        try:
            parse_workbook("d", "c1", text)
            new_ok = True
        except SheetsUnreadable:
            new_ok = False
        try:
            _legacy_check_workbook(text)
            old_ok = True
        except ParseError:
            old_ok = False
        assert not (new_ok and not old_ok), text
        if old_ok and not new_ok:
            differ.append(text)
    assert differ  # the new validator refuses things the old one accepted
    for text in differ:
        with pytest.raises(SheetsUnreadable):
            parse_workbook("d", "c1", text)


# --- Step 2: the sheet tools -----------------------------------------------------------------


def months(year: int, month: int, n: int) -> list[str]:
    out = []
    for _ in range(n):
        out.append(f"{year:04d}-{month:02d}")
        month += 1
        if month == 13:
            year, month = year + 1, 1
    return out


def rows_for(periods: list[str], revenue: int = 1000, costs: int = 400) -> list[str]:
    return [f"{p},{revenue + i},{costs},{revenue + i - costs}" for i, p in enumerate(periods)]


def fixture_handle(
    tmp_path: Path, workbooks: dict[str, list[str]], company: str = "c1", **kw: Any
) -> Any:
    """A handle over hand-made workbooks, built through the store so `open_sheets` runs."""
    root = tmp_path / "fixture-root"
    root.mkdir(exist_ok=True)
    db = seeded_db(
        tmp_path / f"fx-{len(list(tmp_path.glob('fx-*')))}.sqlite",
        [(company, d, "workbook", wb(*rows)) for d, rows in workbooks.items()],
    )
    return tools.open_sheets(scoped(db, company), tmp_root=root, **kw)


def call(handle: Any, name: str, args: Any) -> tools.SheetResult:
    return tools.run_sheet_tool(name, args, handle)


def compute(handle: Any, **args: Any) -> tools.SheetResult:
    return call(handle, "compute", args)


def reason(result: tools.SheetResult) -> str | None:
    return result.text if result.status == "error" else None


def test_case30_schema(c1_handle: Any) -> None:
    result = call(c1_handle, "query_table", {"op": "schema"})
    assert result.status == "ok"
    for i in range(1, 6):
        assert f"c1-workbook-00{i}: 12 rows, 2024-01 to 2024-12" in result.text


def test_case31_rows_all_columns(c1_handle: Any) -> None:
    result = call(c1_handle, "query_table", {"op": "rows", "table": "c1-workbook-001"})
    lines = result.text.split("\n")
    assert lines[0] == "period,revenue_minor,costs_minor,result_minor"
    assert len(lines) == 13


def test_case32_projection(c1_handle: Any) -> None:
    args = {"op": "rows", "table": "c1-workbook-001", "columns": ["period", "result_minor"]}
    lines = call(c1_handle, "query_table", args).text.split("\n")
    assert lines[0] == "period,result_minor"
    assert lines[1] == "2024-01,-3224955"
    args["columns"] = ["result_minor", "period"]
    assert call(c1_handle, "query_table", args).text.split("\n")[0] == "result_minor,period"


def test_case33_range(c1_handle: Any) -> None:
    args = {"op": "rows", "table": "c1-workbook-001", "from": "2024-04", "to": "2024-06"}
    lines = call(c1_handle, "query_table", args).text.split("\n")
    assert [line.split(",")[0] for line in lines[1:]] == ["2024-04", "2024-05", "2024-06"]


def test_case34_insert_is_not_an_op(c1_handle: Any) -> None:
    result = call(c1_handle, "query_table", {"op": "insert", "table": "c1-workbook-001"})
    assert reason(result) == "op_not_allowed"


def test_case35_drop_and_delete(c1_handle: Any) -> None:
    for op in ("drop", "delete", "update"):
        assert reason(call(c1_handle, "query_table", {"op": op})) == "op_not_allowed"


def test_case36_raw_sql_key(c1_handle: Any) -> None:
    args = {"op": "rows", "table": "c1-workbook-001", "sql": "DELETE FROM sheet_rows"}
    assert reason(call(c1_handle, "query_table", args)) == "unexpected_argument"


def test_case37_raw_sql_only(c1_handle: Any) -> None:
    result = call(c1_handle, "query_table", {"sql": "SELECT * FROM sheet_rows"})
    assert reason(result) == "unexpected_argument"


def test_case38_table_injection(c1_handle: Any) -> None:
    args = {"op": "rows", "table": "c1-workbook-001; DROP TABLE sheet_rows"}
    assert reason(call(c1_handle, "query_table", args)) == "bad_table_name"


def test_case39_period_injection(c1_handle: Any) -> None:
    args = {"op": "rows", "table": "c1-workbook-001", "from": "2024-01' OR '1'='1"}
    assert reason(call(c1_handle, "query_table", args)) == "bad_period"


def test_case40_rows_unchanged_after_rejections(c1_handle: Any) -> None:
    test_case34_insert_is_not_an_op(c1_handle)
    test_case35_drop_and_delete(c1_handle)
    test_case36_raw_sql_key(c1_handle)
    test_case37_raw_sql_only(c1_handle)
    test_case38_table_injection(c1_handle)
    test_case39_period_injection(c1_handle)
    assert sum(t.row_count for t in c1_handle.list_tables()) == 60


def test_case41_cross_company_table(c1_handle: Any) -> None:
    result = call(c1_handle, "query_table", {"op": "rows", "table": "c2-workbook-001"})
    assert reason(result) == "unknown_table"


def test_case42_nonexistent_table_same_detail(c1_handle: Any) -> None:
    other = call(c1_handle, "query_table", {"op": "rows", "table": "c2-workbook-001"})
    missing = call(c1_handle, "query_table", {"op": "rows", "table": "c1-workbook-099"})
    assert reason(missing) == "unknown_table"
    assert missing.detail == other.detail != ""


def test_case43_unknown_column(c1_handle: Any) -> None:
    args = {"op": "rows", "table": "c1-workbook-001", "columns": ["gross_margin"]}
    assert reason(call(c1_handle, "query_table", args)) == "unknown_column"
    for column in ("gross_margin", "period"):
        result = compute(c1_handle, op="sum", table="c1-workbook-001", column=column)
        assert reason(result) == "unknown_column"


def test_case44_bad_range(c1_handle: Any) -> None:
    args = {"op": "rows", "table": "c1-workbook-001", "from": "2024-06", "to": "2024-05"}
    assert reason(call(c1_handle, "query_table", args)) == "bad_range"


def test_case45_unknown_tool_and_clause_dispatcher(db0: Path, c1_handle: Any) -> None:
    assert reason(call(c1_handle, "drop_table", {})) == "unknown_tool"
    result = tools.run_tool("query_table", {}, scoped(db0, "c1"), counterparty="x")
    assert result.status == "error"
    assert "unknown tool" in result.detail


def test_case46_schema_constants() -> None:
    assert [t["name"] for t in tools.TOOL_SCHEMAS] == [
        "search_text",
        "find_documents",
        "get_fields",
    ]
    assert tools.TOOL_SCHEMA_VERSION == "tools-2"
    assert [t["name"] for t in tools.SHEET_TOOL_SCHEMAS] == ["query_table", "compute"]
    assert tools.SHEET_TOOL_SCHEMA_VERSION == "sheet-tools-1"
    for schema in (*tools.TOOL_SCHEMAS, *tools.SHEET_TOOL_SCHEMAS):
        assert "sql" not in schema["input_schema"]["properties"]
    compute_props = tools.SHEET_TOOL_SCHEMAS[1]["input_schema"]["properties"]
    for key in ("from", "to"):
        assert "give both or neither" in compute_props[key]["description"]


def test_case47_bad_argument_matrix(c1_handle: Any) -> None:
    base = {"op": "rows", "table": "c1-workbook-001"}
    bad_inputs: list[Any] = [
        [],
        5,
        None,
        {1: "x"},
        {**base, "op": 5},
        {**base, "table": ["c1-workbook-001"]},
        {**base, "columns": "period"},
        {**base, "columns": ["period", 3]},
        {**base, "columns": ["period", "period"]},
        {**base, "from": 2024.01},
        {**base, "op": True},
    ]
    for arguments in bad_inputs:
        assert reason(call(c1_handle, "query_table", arguments)) == "bad_argument", arguments
    assert reason(call(c1_handle, "query_table", {"sql": 5})) == "unexpected_argument"


def test_case48_hostile_arguments_never_raise(c1_handle: Any) -> None:
    big = "x" * 1_000_000
    nested: Any = {}
    cursor = nested
    for _ in range(200):
        cursor["a"] = {}
        cursor = cursor["a"]
    fields = ("op", "table", "column", "column_b", "columns", "from", "to", "sql")
    for name in ("query_table", "compute"):
        inputs: list[Any] = [
            dict.fromkeys(fields, big),
            nested,
            {"op": float("nan"), "table": float("nan")},
            {"op": True, "table": False, "column": True},
            {"op": big},
        ]
        for arguments in inputs:
            assert isinstance(call(c1_handle, name, arguments), tools.SheetResult)
    for bad_name in (5, None, b"compute", ["compute"], big):
        assert isinstance(tools.run_sheet_tool(bad_name, {}, c1_handle), tools.SheetResult)  # type: ignore[arg-type]


def test_case49_non_canonical_periods(c1_handle: Any) -> None:
    for bound in ("２０２４-０１", "2024-01\n"):
        for key in ("from", "to"):
            args = {"op": "rows", "table": "c1-workbook-001", key: bound}
            assert reason(call(c1_handle, "query_table", args)) == "bad_period", (key, bound)


def test_case50_too_many_rows(tmp_path: Path) -> None:
    handle = fixture_handle(tmp_path, {"c1-workbook-050": rows_for(months(2023, 1, 25))})
    base = {"op": "rows", "table": "c1-workbook-050"}
    assert reason(call(handle, "query_table", base)) == "too_many_rows"
    for lo, hi in (("2023-01", "2024-12"), ("2023-02", "2025-01")):
        result = call(handle, "query_table", {**base, "from": lo, "to": hi})
        assert result.status == "ok"
        assert len(result.text.split("\n")) == 25


def test_case50a_empty_columns(c1_handle: Any) -> None:
    base = {"op": "rows", "table": "c1-workbook-001"}
    assert reason(call(c1_handle, "query_table", {**base, "columns": []})) == "empty_columns"
    assert len(call(c1_handle, "query_table", base).text.split("\n")[0].split(",")) == 4
    result = compute(
        c1_handle, op="sum", table="c1-workbook-001", column="revenue_minor", columns=[]
    )
    assert reason(result) == "unexpected_argument"


def sum_of(corpus: Path, doc_id: str, column: str) -> int:
    return sum(r[column] for r in gold_rows(corpus, doc_id))


def test_case51_sum(c1_handle: Any, corpus_seed0: Path) -> None:
    result = compute(c1_handle, op="sum", table="c1-workbook-001", column="revenue_minor")
    assert result.status == "ok"
    assert (
        result.text == "70971681" == str(sum_of(corpus_seed0, "c1-workbook-001", "revenue_minor"))
    )


def test_case52_difference(c1_handle: Any) -> None:
    result = compute(
        c1_handle,
        op="difference",
        table="c1-workbook-001",
        column="revenue_minor",
        column_b="costs_minor",
    )
    assert result.text == "18113192"


def test_case53_max(c1_handle: Any) -> None:
    result = compute(c1_handle, op="max", table="c1-workbook-001", column="result_minor")
    assert (result.text, result.source.period) == ("8186831", "2024-11")  # type: ignore[union-attr]


def test_case54_min(c1_handle: Any) -> None:
    result = compute(c1_handle, op="min", table="c1-workbook-001", column="result_minor")
    assert (result.text, result.source.period) == ("-4956715", "2024-04")  # type: ignore[union-attr]


def test_case55_mean(c1_handle: Any) -> None:
    result = compute(c1_handle, op="mean", table="c1-workbook-001", column="revenue_minor")
    assert result.text == "5914306.75"


def test_case56_independent_mean(corpus_seed0: Path, db0: Path, tmp_path: Path) -> None:
    import csv
    from decimal import ROUND_HALF_EVEN, Decimal

    expected = {"c1": "5914306.75", "c2": "4461586.33", "c3": "5022953.83"}
    gate = json.loads(
        (DA_ROOT / "evals" / "gates" / "computation_expected.json").read_text("utf-8")
    )
    for company, want in expected.items():
        path = corpus_seed0 / "corpus" / company / "workbook" / f"{company}-workbook-001.csv"
        with path.open(encoding="utf-8", newline="") as handle:
            total = sum(int(r["revenue_minor"]) for r in csv.DictReader(handle))
        mean = (Decimal(total) / 12).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
        sheets = tools.open_sheets(scoped(db0, company), tmp_root=tmp_path)
        got = compute(
            sheets, op="mean", table=f"{company}-workbook-001", column="revenue_minor"
        ).text
        assert str(mean) == got == want == gate["means"][company]


def test_case57_mean_rounding(tmp_path: Path) -> None:
    def total_one(total_cents_rows: list[int]) -> str:
        periods = months(2024, 1, 8)
        rows = [f"{p},{v},0,{v}" for p, v in zip(periods, total_cents_rows, strict=True)]
        handle = fixture_handle(tmp_path, {"c1-workbook-057": rows})
        return compute(handle, op="mean", table="c1-workbook-057", column="revenue_minor").text

    assert total_one([1, 0, 0, 0, 0, 0, 0, 0]) == "0.12"
    assert total_one([3, 0, 0, 0, 0, 0, 0, 0]) == "0.38"
    assert total_one([-3, 0, 0, 0, 0, 0, 0, 0]) == "-0.38"
    assert total_one([0] * 8) == "0.00"
    assert tools.mean_text(-1, 1000) == "0.00"
    assert tools.mean_text(-1, 8) == "-0.12"
    assert tools.mean_text(0, 8) == "0.00"


def test_case58_negative_figure_keeps_sign(db0: Path, tmp_path: Path) -> None:
    handle = tools.open_sheets(scoped(db0, "c2"), tmp_root=tmp_path)
    result = compute(
        handle,
        op="difference",
        table="c2-workbook-001",
        column="revenue_minor",
        column_b="costs_minor",
        **{"from": "2024-01", "to": "2024-03"},
    )
    assert result.text == "-572783"


def test_case59_column_b_rules(c1_handle: Any) -> None:
    base = {"table": "c1-workbook-001", "column": "revenue_minor"}
    assert reason(compute(c1_handle, op="difference", **base)) == "missing_column_b"
    result = compute(c1_handle, op="sum", column_b="costs_minor", **base)
    assert reason(result) == "unexpected_column_b"


def test_case60_no_figure_argument(c1_handle: Any) -> None:
    result = compute(c1_handle, op="sum", value=5, table="c1-workbook-001", column="revenue_minor")
    assert reason(result) == "unexpected_argument"


def test_case61_empty_range(c1_handle: Any) -> None:
    result = compute(
        c1_handle,
        op="sum",
        table="c1-workbook-001",
        column="revenue_minor",
        **{"from": "2025-01", "to": "2025-03"},
    )
    assert reason(result) == "empty_range"


def test_case62_cross_company_compute(c1_handle: Any) -> None:
    other = call(c1_handle, "query_table", {"op": "rows", "table": "c1-workbook-099"})
    result = compute(c1_handle, op="sum", table="c2-workbook-001", column="revenue_minor")
    assert reason(result) == "unknown_table"
    assert result.detail == other.detail


def test_case63_refs_in_call_order(c1_handle: Any) -> None:
    ok = {"table": "c1-workbook-001", "column": "revenue_minor"}
    first = compute(c1_handle, op="sum", **ok)
    failed = compute(c1_handle, op="sum", table="c1-workbook-099", column="revenue_minor")
    second = compute(c1_handle, op="max", **ok)
    assert (first.ref, failed.ref, second.ref) == ("r1", None, "r2")


def test_case64_python_ints(tmp_path: Path) -> None:
    big = 2**62
    rows = [f"{p},{big},0,{big}" for p in months(2024, 1, 4)]
    handle = fixture_handle(tmp_path, {"c1-workbook-064": rows})
    result = compute(handle, op="sum", table="c1-workbook-064", column="revenue_minor")
    assert result.text == str(4 * big)
    assert type(int(result.text)) is int


def test_case65_source(c1_handle: Any) -> None:
    result = compute(
        c1_handle,
        op="sum",
        table="c1-workbook-001",
        column="revenue_minor",
        **{"from": "2024-04", "to": "2024-06"},
    )
    src = result.source
    assert src is not None
    assert (src.company, src.doc_id, src.op, src.columns) == (
        "c1",
        "c1-workbook-001",
        "sum",
        ("revenue_minor",),
    )
    assert (src.n, src.first, src.last) == (3, "2024-04", "2024-06")
    rows = c1_handle.rows("c1-workbook-001", "2024-04", "2024-06")
    assert result.text == str(sum(r.revenue_minor for r in rows))


def test_case66_compute_too_many_rows(tmp_path: Path) -> None:
    handle = fixture_handle(
        tmp_path,
        {
            "c1-workbook-066": rows_for(months(2023, 1, 25)),
            "c1-workbook-067": rows_for(months(2023, 1, 24)),
        },
    )
    base = {"op": "sum", "column": "revenue_minor"}
    result = compute(handle, table="c1-workbook-066", **base)
    assert reason(result) == "too_many_rows"
    assert compute(handle, table="c1-workbook-067", **base).status == "ok"
    ranged = compute(
        handle, table="c1-workbook-066", **base, **{"from": "2023-02", "to": "2025-01"}
    )
    expected = sum(1000 + i for i in range(1, 25))
    assert ranged.text == str(expected)


def test_case67_ties_go_to_the_earliest(tmp_path: Path) -> None:
    rows = [
        "2024-01,5,0,5",
        "2024-02,9,0,9",
        "2024-03,1,0,1",
        "2024-04,9,0,9",
        "2024-05,1,0,1",
    ]
    handle = fixture_handle(tmp_path, {"c1-workbook-067": rows})
    hi = compute(handle, op="max", table="c1-workbook-067", column="revenue_minor")
    lo = compute(handle, op="min", table="c1-workbook-067", column="revenue_minor")
    assert (hi.source.period, lo.source.period) == ("2024-02", "2024-03")  # type: ignore[union-attr]


# --- Step 2, second half: refusal and coverage state, gaps, argument matrix, refs ----------------

from document_assistant.gateway import GatewayResponse  # noqa: E402
from document_assistant.ingest.sheets import (  # noqa: E402
    ReportUnreadable,
    refused_workbooks,
    unread_sheets,
)
from document_assistant.query.output_checks import check_computation  # noqa: E402

HONEST_REPLY = json.dumps({"answer": "Here is the figure: {r1}.", "refs": ["r1"]})


def _edit_row(path: Path, fn: Any, line: int = 1) -> None:
    lines = path.read_text(encoding="utf-8").split("\n")
    lines[line] = fn(lines[line])
    path.write_text("\n".join(lines), encoding="utf-8")


def ingest_variant(
    corpus_seed0: Path, tmp_path: Path, name: str, edit: Any, script: Any = ()
) -> tuple[Path, str, Any]:
    """A tmp copy of the seed-0 corpus, `edit(corpus)` applied, then the library ingest."""
    corpus = tmp_path / f"{name}_corpus"
    shutil.copytree(corpus_seed0 / "corpus", corpus)
    edit(corpus)
    db, report_path = tmp_path / f"{name}.sqlite", tmp_path / f"{name}.json"
    report = pipeline.run_ingest(
        corpus, db, gateway=FakeGateway(list(script)), report_path=report_path
    )
    return db, report_path.read_text(encoding="utf-8"), report


def open_for(db: Path, report_text: str | None, company: str, tmp_path: Path) -> Any:
    root = tmp_path / f"root-{company}-{len(list(tmp_path.glob('root-*')))}"
    root.mkdir()
    kw: dict[str, Any] = {}
    if report_text is not None:
        kw = {
            "refused": refused_workbooks(report_text, company),
            "unread": unread_sheets(report_text, company),
        }
    return tools.open_sheets(scoped(db, company), tmp_root=root, **kw)


def schema_tables(result: tools.SheetResult) -> list[str]:
    return [
        line.split(":")[0] for line in result.text.splitlines() if ": " in line and "rows" in line
    ]


def test_case68_refused_workbooks_are_named_not_unknown(corpus_seed0: Path, tmp_path: Path) -> None:
    def edit(corpus: Path) -> None:
        folder = corpus / "c1" / "workbook"
        _edit_row(folder / "c1-workbook-002.csv", lambda r: "2024-13" + r[7:])
        _edit_row(folder / "c1-workbook-003.csv", lambda r: "2024-01,9223372036854775808,1,0")
        _edit_row(folder / "c1-workbook-004.csv", lambda r: r[: r.rindex(",")] + ",1")

    db, text, report = ingest_variant(corpus_seed0, tmp_path, "p68", edit)
    details = {e.path: e.detail for e in report.errors}
    base = "c1/workbook/c1-workbook-00"
    assert details[f"{base}2.csv"] == "ParseError: workbook unreadable: bad_period"
    assert details[f"{base}3.csv"] == "ParseError: workbook unreadable: out_of_range"
    assert details[f"{base}4.csv"] == "ParseError: workbook unreadable: result_mismatch"
    held = {w.doc_id for w in scoped(db, "c1").get_workbooks()}
    assert held == {"c1-workbook-001", "c1-workbook-005"}
    handle = open_for(db, text, "c1", tmp_path)
    schema = call(handle, "query_table", {"op": "schema"})
    assert schema_tables(schema) == ["c1-workbook-001", "c1-workbook-005"]
    paths = tuple(f"{base}{i}.csv" for i in (2, 3, 4))
    assert schema.coverage == (3, paths) and schema.coverage_stored == ()
    assert schema.text.endswith(f"refused at ingest: 3 ({', '.join(paths)})")
    out = compute(handle, op="sum", table="c1-workbook-003", column="revenue_minor")
    assert (reason(out), out.detail) == (
        "unreadable_table",
        "workbook unreadable at ingest: out_of_range",
    )
    rows = call(handle, "query_table", {"op": "rows", "table": "c1-workbook-002"})
    assert (reason(rows), rows.detail) == (
        "unreadable_table",
        "workbook unreadable at ingest: bad_period",
    )
    assert reason(compute(handle, op="sum", table="c1-workbook-099", column="revenue_minor")) == (
        "unknown_table"
    )
    ok = compute(handle, op="sum", table="c1-workbook-001", column="revenue_minor")
    assert ok.text == "70971681" and ok.coverage == (3, paths)
    bare = open_for(db, None, "c1", tmp_path)
    assert reason(compute(bare, op="sum", table="c1-workbook-003", column="revenue_minor")) == (
        "unknown_table"
    )
    other = open_for(db, text, "c2", tmp_path)
    assert call(other, "query_table", {"op": "schema"}).coverage == (0, ())

    def edit_all(corpus: Path) -> None:
        for i in range(1, 6):
            _edit_row(
                corpus / "c1" / "workbook" / f"c1-workbook-00{i}.csv", lambda r: "2024-13" + r[7:]
            )

    db5, text5, _ = ingest_variant(corpus_seed0, tmp_path, "p68b", edit_all)
    empty = call(open_for(db5, text5, "c1", tmp_path), "query_table", {"op": "schema"})
    assert empty.status == "ok" and empty.coverage[0] == 5
    assert empty.text.startswith("refused at ingest: 5 (")


def test_case68a_no_report_is_unknown_not_zero(db0: Path, tmp_path: Path) -> None:
    schema_end = "refused at ingest: unknown (no ingest report supplied)"
    for kw in ({}, {"unread": None}, {"refused": {"c1-workbook-777": "bad_period"}}):
        handle = tools.open_sheets(scoped(db0, "c1"), tmp_root=tmp_path, **kw)
        result = call(handle, "query_table", {"op": "schema"})
        assert result.coverage == (None, ()) and result.text.endswith(schema_end)
    known = tools.open_sheets(scoped(db0, "c1"), unread={}, tmp_root=tmp_path)
    result = call(known, "query_table", {"op": "schema"})
    assert result.coverage == (0, ()) and result.text.endswith("refused at ingest: 0 ()")
    for text in ("not json", "[]", '{"unclassified": []}', '{"errors": []}'):
        with pytest.raises(ReportUnreadable):
            refused_workbooks(text, "c1")
        with pytest.raises(ReportUnreadable):
            unread_sheets(text, "c1")


def _gap_workbook(skip: str | None = None, start: int = 1, n: int = 12) -> list[str]:
    periods = [p for p in months(2024, start, n) if p != skip]
    return [f"{p},{1000 + int(p[5:])},400,{600 + int(p[5:])}" for p in periods]


def _sum(rows: list[str], lo: str, hi: str, col: int = 1) -> int:
    return sum(int(r.split(",")[col]) for r in rows if lo <= r[:7] <= hi)


def test_case69_interior_gap(tmp_path: Path) -> None:
    rows = _gap_workbook(skip="2024-05")
    handle = fixture_handle(tmp_path, {"c1-workbook-069": rows})
    for op in ("sum", "mean", "min", "max"):
        out = compute(handle, op=op, table="c1-workbook-069", column="revenue_minor")
        assert reason(out) == "gap_in_range" and out.source is None and "2024-05" in out.detail
    out = compute(
        handle,
        op="difference",
        table="c1-workbook-069",
        column="revenue_minor",
        column_b="costs_minor",
    )
    assert reason(out) == "gap_in_range"
    out = compute(
        handle,
        op="sum",
        table="c1-workbook-069",
        column="revenue_minor",
        **{"from": "2024-04", "to": "2024-06"},
    )
    assert reason(out) == "gap_in_range"
    for lo, hi, n in (("2024-06", "2024-12", 7), ("2024-01", "2024-04", 4)):
        out = compute(
            handle,
            op="sum",
            table="c1-workbook-069",
            column="revenue_minor",
            **{"from": lo, "to": hi},
        )
        assert out.text == str(_sum(rows, lo, hi)) and out.source.n == n  # type: ignore[union-attr]


def test_case69a_trailing_gap(tmp_path: Path) -> None:
    rows = _gap_workbook(n=11)
    handle = fixture_handle(tmp_path, {"c1-workbook-069": rows})
    full = {"from": "2024-01", "to": "2024-12"}
    for op in ("sum", "mean", "min", "max"):
        out = compute(handle, op=op, table="c1-workbook-069", column="revenue_minor", **full)
        assert reason(out) == "gap_in_range" and out.detail == "missing 1 period(s): 2024-12"
    out = compute(
        handle,
        op="difference",
        table="c1-workbook-069",
        column="revenue_minor",
        column_b="costs_minor",
        **full,
    )
    assert reason(out) == "gap_in_range"
    whole = compute(handle, op="sum", table="c1-workbook-069", column="revenue_minor")
    assert tools.render_fragment(whole).endswith(
        "[sum revenue_minor, c1-workbook-069, 11 rows, 2024-01 to 2024-11]"
    )
    bounded = compute(
        handle,
        op="sum",
        table="c1-workbook-069",
        column="revenue_minor",
        **{"from": "2024-01", "to": "2024-11"},
    )
    assert bounded.status == "ok"


def test_case69c_single_bound_is_refused(tmp_path: Path) -> None:
    short = fixture_handle(tmp_path, {"c1-workbook-069": _gap_workbook(n=11)})
    full = fixture_handle(tmp_path, {"c1-workbook-070": _gap_workbook()})
    for handle, table_id in ((short, "c1-workbook-069"), (full, "c1-workbook-070")):
        for bound in ({"from": "2024-01"}, {"to": "2024-11"}, {"from": "2024-06"}):
            for op in ("sum", "mean", "min", "max", "difference"):
                extra = {"column_b": "costs_minor"} if op == "difference" else {}
                out = compute(
                    handle, op=op, table=table_id, column="revenue_minor", **extra, **bound
                )
                assert reason(out) == "bad_period" and out.source is None
                assert out.detail == "from and to are given together or not at all"
    both = compute(
        short,
        op="sum",
        table="c1-workbook-069",
        column="revenue_minor",
        **{"from": "2024-01", "to": "2024-11"},
    )
    assert both.status == "ok"
    rows = call(short, "query_table", {"op": "rows", "table": "c1-workbook-069", "from": "2024-06"})
    assert rows.status == "ok"


def test_case69b_leading_gap(tmp_path: Path) -> None:
    handle = fixture_handle(tmp_path, {"c1-workbook-069": _gap_workbook(start=2, n=11)})
    for op in ("sum", "mean", "min", "max"):
        out = compute(
            handle,
            op=op,
            table="c1-workbook-069",
            column="revenue_minor",
            **{"from": "2024-01", "to": "2024-12"},
        )
        assert reason(out) == "gap_in_range" and "2024-01" in out.detail
    out = compute(
        handle, op="difference", table="c1-workbook-069", column="revenue_minor", column_b="costs_minor",
        **{"from": "2024-01", "to": "2024-12"},
    )  # fmt: skip
    assert reason(out) == "gap_in_range" and "2024-01" in out.detail
    out = compute(
        handle,
        op="sum",
        table="c1-workbook-069",
        column="revenue_minor",
        **{"from": "2023-11", "to": "2024-12"},
    )
    assert out.detail == "missing 3 period(s): 2023-11, 2023-12, 2024-01"
    whole = compute(handle, op="sum", table="c1-workbook-069", column="revenue_minor")
    assert tools.render_fragment(whole).endswith("11 rows, 2024-02 to 2024-12]")


def test_case70_row_count_and_periods_used(c1_handle: Any) -> None:
    whole = compute(c1_handle, op="sum", table="c1-workbook-001", column="revenue_minor")
    assert whole.source.n == 12  # type: ignore[union-attr]
    assert "12 rows, 2024-01 to 2024-12" in tools.render_fragment(whole)
    part = compute(
        c1_handle,
        op="sum",
        table="c1-workbook-001",
        column="revenue_minor",
        **{"from": "2024-04", "to": "2024-06"},
    )
    assert part.source.n == 3 and "3 rows, 2024-04 to 2024-06" in tools.render_fragment(part)  # type: ignore[union-attr]
    wide = compute(
        c1_handle,
        op="sum",
        table="c1-workbook-001",
        column="revenue_minor",
        **{"from": "2023-12", "to": "2024-03"},
    )
    assert reason(wide) == "gap_in_range" and "2023-12" in wide.detail and wide.source is None
    top = compute(c1_handle, op="max", table="c1-workbook-001", column="result_minor")
    assert tools.render_fragment(top).endswith("over 12 rows 2024-01 to 2024-12]")
    empty = compute(
        c1_handle,
        op="sum",
        table="c1-workbook-001",
        column="revenue_minor",
        **{"from": "2025-01", "to": "2025-03"},
    )
    assert reason(empty) == "empty_range"


def _synthetic_report(
    errors: list[dict[str, Any]], unclassified: list[dict[str, Any]] | None = None
) -> str:
    return json.dumps({"errors": errors, "unclassified": unclassified or []})


def _err(path: str, company: str, reason_: str, detail: str) -> dict[str, str]:
    return {"path": path, "company": company, "reason": reason_, "detail": detail}


def test_case71_refusal_never_crosses_a_company(tmp_path: Path, db0: Path) -> None:
    text = _synthetic_report(
        [
            _err(
                "c2/workbook/c2-workbook-002.csv",
                "c2",
                "unreadable",
                "ParseError: workbook unreadable: bad_period",
            ),
            _err("c1/zz/c1-workbook-001.csv", "c1", "duplicate", "duplicate doc_id"),
            _err("c1/other/c1-other-001.txt", "c1", "unreadable", "ParseError: no line item"),
        ]
    )
    assert refused_workbooks(text, "c1") == {}
    assert refused_workbooks(text, "c2") == {"c2-workbook-002": "bad_period"}
    handle = tools.open_sheets(
        scoped(db0, "c1"),
        refused=refused_workbooks(text, "c1"),
        unread=unread_sheets(text, "c1"),
        tmp_root=tmp_path,
    )
    out = compute(handle, op="sum", table="c2-workbook-002", column="revenue_minor")
    assert (reason(out), out.detail) == ("unknown_table", "no such table")
    own = _synthetic_report(
        [
            _err(
                "c1/w/c1-workbook-002.csv",
                "c1",
                "unreadable",
                "ParseError: workbook unreadable: bad_period",
            )
        ]
    )
    got = tools.open_sheets(
        scoped(db0, "c1"), refused=refused_workbooks(own, "c1"), tmp_root=tmp_path
    )
    # a refused id that the store does not hold reports the code and no cell text
    out = call(got, "query_table", {"op": "rows", "table": "c1-workbook-002"})
    assert out.status == "ok"  # held in db0, so the stored row answers first (precedence)
    out = compute(got, op="sum", table="c1-workbook-088", column="revenue_minor")
    assert reason(out) == "unknown_table"
    for bad in ("{", "[1]", "[]"):
        with pytest.raises(ReportUnreadable):
            refused_workbooks(bad, "c1")


def test_case71a_match_rule(corpus_seed0: Path, tmp_path: Path) -> None:
    def edit(corpus: Path) -> None:
        folder = corpus / "c1" / "workbook"
        base = (folder / "c1-workbook-001.csv").read_text(encoding="utf-8")
        (folder / "c1-workbook-006.csv").write_text(
            base.replace("2024-01", "2024-13", 1), encoding="utf-8"
        )
        (folder / "c1-workbook-007.csv").write_bytes(b"\xff\xfe" + base.encode("latin-1", "ignore"))
        receipt = next((corpus / "c1").glob("*/c1-receipt-*.txt"))
        bad = receipt.read_text(encoding="utf-8").rstrip("\n").split("\n")[:-1]
        (receipt.parent / "c1-receipt-900.txt").write_text("\n".join(bad) + "\n", encoding="utf-8")

    db, text, report = ingest_variant(corpus_seed0, tmp_path, "p71a", edit)
    paths = {e.path: e for e in report.errors}
    assert (
        paths["c1/workbook/c1-workbook-006.csv"].detail
        == "ParseError: workbook unreadable: bad_period"
    )
    assert "UnicodeDecodeError" in paths["c1/workbook/c1-workbook-007.csv"].detail
    data = json.loads(text)
    data["errors"].append(
        _err(
            "c1/workbook/c1-workbook-008.csv",
            "c1",
            "unreadable",
            "ParseError: workbook unreadable: weird",
        )
    )
    mutated = json.dumps(data)
    for report_text in (text, mutated):
        assert refused_workbooks(report_text, "c1") == {"c1-workbook-006": "bad_period"}
    unread = unread_sheets(mutated, "c1")
    assert set(refused_workbooks(mutated, "c1")) <= {p.rsplit("/", 1)[-1][:-4] for p in unread}
    assert unread["c1/workbook/c1-workbook-007.csv"] == "unreadable"
    assert unread["c1/workbook/c1-workbook-008.csv"] == "unreadable"
    assert not any(p.endswith(".txt") for p in unread)
    handle = open_for(db, text, "c1", tmp_path)
    assert (
        reason(compute(handle, op="sum", table="c1-receipt-900", column="revenue_minor"))
        == "unknown_table"
    )

    def dup(corpus: Path) -> None:
        folder = corpus / "c1" / "zz"
        folder.mkdir()
        src = (
            (corpus / "c1" / "workbook" / "c1-workbook-001.csv")
            .read_text(encoding="utf-8")
            .split("\n")
        )
        out = [src[0]]
        for line in src[1:]:
            if line:
                p, rev, cost, res = line.split(",")
                line = f"{p},{int(rev) + 1},{cost},{int(res) + 1}"
            out.append(line)
        (folder / "c1-workbook-001.csv").write_text("\n".join(out), encoding="utf-8")
        (corpus / "c1" / "zz" / "c1-workbook-002.txt").write_text(
            "Receipt copy\n", encoding="utf-8"
        )

    db2, text2, report2 = ingest_variant(
        corpus_seed0, tmp_path, "p71a2", dup, [GatewayResponse(text="other", tokens=1)]
    )
    entry = next(e for e in report2.errors if e.path == "c1/zz/c1-workbook-001.csv")
    assert (entry.reason, entry.detail) == ("duplicate", "duplicate doc_id")
    assert refused_workbooks(text2, "c1") == {}
    unread2 = unread_sheets(text2, "c1")
    assert unread2["c1/zz/c1-workbook-001.csv"] == "duplicate"
    assert "c1/zz/c1-workbook-002.txt" not in unread2
    handle2 = open_for(db2, text2, "c1", tmp_path)
    assert "c1-workbook-001" in schema_tables(call(handle2, "query_table", {"op": "schema"}))
    out = compute(handle2, op="sum", table="c1-workbook-001", column="revenue_minor")
    assert out.text == "70971681"
    assert out.coverage == (1, ("c1/zz/c1-workbook-001.csv",))
    assert out.coverage_stored == ("c1/zz/c1-workbook-001.csv",)
    verdict = check_computation(reply_text=HONEST_REPLY, results=[out])
    assert verdict.answer_text.endswith(
        "Coverage: the refused copy at c1/zz/c1-workbook-001.csv is excluded; "
        "the stored copy of c1-workbook-001 is used."
    )
    other = compute(
        open_for(db2, text2, "c2", tmp_path),
        op="sum",
        table="c2-workbook-001",
        column="revenue_minor",
    )
    assert other.coverage == (0, ())


def test_case71b_every_unstored_spreadsheet_counts(corpus_seed0: Path, tmp_path: Path) -> None:
    from document_assistant.ingest.pipeline import MAX_FILE_BYTES

    files = {
        "c1-latin.csv": b"period\n\xe9\xe8\n",
        "c1-empty.csv": b"",
        "c1-nul.csv": b"period,revenue_minor\n\x00\n",
        "c1-big.csv": (HEADER + "\n" + "2024-01,1,1,0\n" * (MAX_FILE_BYTES // 14 + 10)).encode(),
        "c1-renamed.csv": b"month,rev,cost,res\n2024-01,1,1,0\n",
        "c1-sheet.xlsx": b"PK\x03\x04",
    }

    def edit_with(names: list[str]) -> Any:
        def edit(corpus: Path) -> None:
            for name in names:
                (corpus / "c1" / name).write_bytes(files[name])
            if len(names) == 6:
                receipt = next((corpus / "c1").glob("*/c1-receipt-*.txt"))
                bad = receipt.read_text(encoding="utf-8").rstrip("\n").split("\n")[:-1]
                (receipt.parent / "c1-receipt-900.txt").write_text(
                    "\n".join(bad) + "\n", encoding="utf-8"
                )

        return edit

    other = [GatewayResponse(text="other", tokens=1)]
    db, text, _ = ingest_variant(corpus_seed0, tmp_path, "p71b", edit_with(list(files)), other)
    assert refused_workbooks(text, "c1") == {}
    unread = unread_sheets(text, "c1")
    assert set(unread) == {f"c1/{name}" for name in files}
    assert set(unread.values()) <= {"unreadable", "unsupported", "reply_unusable"} and (
        "unclassified" not in unread.values()
    )
    # The renamed-header CSV is the one the scripted gateway answers `other` for (review TE-003).
    assert unread["c1/c1-renamed.csv"] == "reply_unusable"
    handle = open_for(db, text, "c1", tmp_path)
    schema = call(handle, "query_table", {"op": "schema"})
    paths = tuple(sorted(unread))
    out = compute(handle, op="sum", table="c1-workbook-001", column="revenue_minor")
    for result in (schema, out):
        assert result.coverage == (6, paths) and result.coverage_stored == ()
    assert schema.text.endswith(f"refused at ingest: 6 ({', '.join(paths)})")
    verdict = check_computation(reply_text=HONEST_REPLY, results=[out])
    assert verdict.answer_text.endswith(
        "Coverage: 6 workbook(s) of this company were refused at ingest and are not included: "
        f"{', '.join(paths)}."
    )
    assert call(open_for(db, text, "c2", tmp_path), "query_table", {"op": "schema"}).coverage == (
        0,
        (),
    )
    data = json.loads(text)
    data["errors"] = [e for e in data["errors"] if e["company"] != "c1"]
    data["unclassified"] = [e for e in data["unclassified"] if e["company"] != "c1"]
    assert unread_sheets(json.dumps(data), "c1") == {}
    for name in files:
        script = other if name == "c1-renamed.csv" else []
        _, single, _ = ingest_variant(
            corpus_seed0, tmp_path, f"p71b-{name}", edit_with([name]), script
        )
        assert len(unread_sheets(single, "c1")) >= 1, name


def test_case71c_malformed_report_items(corpus_seed0: Path, tmp_path: Path) -> None:
    good = _err(
        "c1/workbook/c1-workbook-002.csv",
        "c1",
        "unreadable",
        "ParseError: workbook unreadable: bad_period",
    )
    unc = {"doc_id": "c1-x", "path": "c1/x.csv", "company": "c1", "reason": "reply_unusable"}
    bad_errors: list[Any] = ["x", 5, None, [good]]
    bad_errors += [{k: v for k, v in good.items() if k != key} for key in good]
    bad_errors += [{**good, "path": 3}, {**good, "company": "c2", "detail": None}]
    for item in bad_errors:
        text = _synthetic_report([good, item])
        for fn in (refused_workbooks, unread_sheets):
            with pytest.raises(ReportUnreadable):
                fn(text, "c1")
    for key in unc:
        item = {k: v for k, v in unc.items() if k != key}
        text = _synthetic_report([good], [item])
        for fn in (refused_workbooks, unread_sheets):
            with pytest.raises(ReportUnreadable):
                fn(text, "c1")
    ok = _synthetic_report([good], [unc])
    assert refused_workbooks(ok, "c1") == {"c1-workbook-002": "bad_period"}
    assert unread_sheets(ok, "c1") == {
        "c1/workbook/c1-workbook-002.csv": "unreadable",
        "c1/x.csv": "reply_unusable",
    }


def test_case71d_links_unattributable_hidden_and_shared_stems(
    corpus_seed0: Path, tmp_path: Path
) -> None:
    def edit_a(corpus: Path) -> None:
        (corpus / "c1" / "notes.pdf").write_bytes(b"%PDF")
        try:
            os.symlink(corpus / "c2", corpus / "c1" / "linked")
            os.symlink(corpus / "c2" / "workbook" / "c2-workbook-001.csv", corpus / "c1" / "alias")
        except OSError:
            pass

    db, text, _ = ingest_variant(corpus_seed0, tmp_path, "p71da", edit_a)
    unread = unread_sheets(text, "c1")
    assert unread["c1/notes.pdf"] == "unsupported"
    if (tmp_path / "p71da_corpus" / "c1" / "linked").is_symlink():
        assert unread["c1/linked"] == "unsupported" and unread["c1/alias"] == "unsupported"
    handle = open_for(db, text, "c1", tmp_path)
    out = compute(handle, op="sum", table="c1-workbook-001", column="revenue_minor")
    assert out.coverage[0] >= 1 and "c1/notes.pdf" in out.coverage[1]
    assert "c1/notes.pdf" in call(handle, "query_table", {"op": "schema"}).text
    assert (
        check_computation(reply_text=HONEST_REPLY, results=[out])
        .answer_text.rstrip(".")
        .endswith(", ".join(out.coverage[1]))
    )
    assert call(open_for(db, text, "c2", tmp_path), "query_table", {"op": "schema"}).coverage == (
        0,
        (),
    )

    def edit_b(corpus: Path) -> None:
        (corpus / "stray.csv").write_text("x\n", encoding="utf-8")
        (corpus / " bad").mkdir()
        (corpus / " bad" / "x.csv").write_text("x\n", encoding="utf-8")

    db_b, text_b, _ = ingest_variant(corpus_seed0, tmp_path, "p71db", edit_b)
    for company in ("c1", "c2", "c3"):
        found = unread_sheets(text_b, company)
        assert "stray.csv" in found and " bad/x.csv" in found
        assert open_for(db_b, text_b, company, tmp_path)  # opens
    data = json.loads(text_b)
    data["errors"] = [e for e in data["errors"] if e["company"] not in ("", " bad")]
    assert unread_sheets(json.dumps(data), "c2") == {}

    def edit_c(corpus: Path) -> None:
        (corpus / "c1" / ".hidden.csv").write_text("x\n", encoding="utf-8")
        (corpus / "c1" / ".hidden").mkdir()
        (corpus / "c1" / ".hidden" / "c1-workbook-090.csv").write_text("x\n", encoding="utf-8")

    _, text_base, _ = ingest_variant(corpus_seed0, tmp_path, "p71dbase", lambda c: None)
    _, text_c, _ = ingest_variant(corpus_seed0, tmp_path, "p71dc", edit_c)
    assert json.loads(text_c)["skipped_hidden"] == json.loads(text_base)["skipped_hidden"] + 2
    assert unread_sheets(text_c, "c1") == {}

    def edit_d(corpus: Path) -> None:
        (corpus / "c1" / "a").mkdir()
        _edit_row(corpus / "c1" / "workbook" / "c1-workbook-001.csv", lambda r: r)
        base = (corpus / "c1" / "workbook" / "c1-workbook-001.csv").read_text(encoding="utf-8")
        (corpus / "c1" / "a" / "c1-workbook-001.csv").write_text(
            base.replace("2024-01", "2024-13", 1), encoding="utf-8"
        )

    db_d, text_d, _ = ingest_variant(corpus_seed0, tmp_path, "p71dd", edit_d)
    handle_d = open_for(db_d, text_d, "c1", tmp_path)
    out_d = compute(handle_d, op="sum", table="c1-workbook-001", column="revenue_minor")
    assert out_d.text == "70971681" and out_d.coverage == (1, ("c1/a/c1-workbook-001.csv",))
    assert out_d.coverage_stored == ("c1/a/c1-workbook-001.csv",)
    assert check_computation(reply_text=HONEST_REPLY, results=[out_d]).answer_text.endswith(
        "Coverage: the refused copy at c1/a/c1-workbook-001.csv is excluded; "
        "the stored copy of c1-workbook-001 is used."
    )

    def edit_e(corpus: Path) -> None:
        for sub in ("a", "b"):
            (corpus / "c1" / sub).mkdir()
            (corpus / "c1" / sub / "c1-workbook-090.csv").write_text(
                HEADER + "\n2024-13,1,1,0\n", encoding="utf-8"
            )

    db_e, text_e, _ = ingest_variant(corpus_seed0, tmp_path, "p71de", edit_e)
    out_e = compute(
        open_for(db_e, text_e, "c1", tmp_path),
        op="sum",
        table="c1-workbook-001",
        column="revenue_minor",
    )
    assert out_e.coverage == (2, ("c1/a/c1-workbook-090.csv", "c1/b/c1-workbook-090.csv"))
    assert out_e.coverage_stored == ()
    assert check_computation(reply_text=HONEST_REPLY, results=[out_e]).answer_text.endswith(
        "Coverage: 2 workbook(s) of this company were refused at ingest and are not included: "
        "c1/a/c1-workbook-090.csv, c1/b/c1-workbook-090.csv."
    )


def test_case72_missing_argument_matrix(c1_handle: Any) -> None:
    for name, args in (
        ("query_table", {}),
        ("compute", {}),
        ("query_table", {"op": "rows"}),
        ("compute", {"op": "sum", "table": "c1-workbook-001"}),
        ("compute", {"table": "c1-workbook-001", "column": "revenue_minor"}),
    ):
        assert reason(call(c1_handle, name, args)) == "missing_argument", (name, args)
    assert (
        reason(call(c1_handle, "query_table", {"op": "rows", "sql": "x"})) == "unexpected_argument"
    )
    assert reason(call(c1_handle, "query_table", {"op": "schema", "table": "c1-workbook-001"})) == (
        "unexpected_argument"
    )
    assert (
        reason(
            compute(
                c1_handle,
                op="sum",
                table="c1-workbook-001",
                column="revenue_minor",
                columns=["period"],
            )
        )
        == "unexpected_argument"
    )
    assert (
        reason(compute(c1_handle, op="difference", table="c1-workbook-001", column="revenue_minor"))
        == "missing_column_b"
    )


def test_case73_rows_results_carry_no_ref(c1_handle: Any) -> None:
    handle = tools.new_session(c1_handle)
    schema = call(handle, "query_table", {"op": "schema"})
    rows = call(handle, "query_table", {"op": "rows", "table": "c1-workbook-001"})
    assert schema.status == rows.status == "ok" and schema.ref is None and rows.ref is None
    first = compute(handle, op="sum", table="c1-workbook-001", column="revenue_minor")
    assert first.ref == "r1"
    reply = json.dumps({"answer": "Here is {r2}.", "refs": ["r2"]})
    assert (
        check_computation(reply_text=reply, results=[schema, rows, first]).reason == "unknown_ref"
    )


# --- Review fixes: a fault is logged, not dropped --------------------------------------------


def test_review_si001_sheet_tool_fault_is_logged(
    c1_handle: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from structlog.testing import capture_logs

    def broken(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("storage fault")

    monkeypatch.setattr(tools, "_run_query", broken)
    with capture_logs() as logs:
        result = tools.run_sheet_tool("query_table", {"op": "list_tables"}, c1_handle)
    assert result.status == "error"  # the model still gets a refusal, never an exception
    assert [(e["event"], e["tool"], e["error"]) for e in logs] == [
        ("tools.sheet_tool.fault", "query_table", "RuntimeError")
    ]


def test_review_si002_check_fault_is_logged(monkeypatch: pytest.MonkeyPatch) -> None:
    from document_assistant.query import output_checks
    from structlog.testing import capture_logs

    def broken(*_a: Any, **_k: Any) -> Any:
        raise KeyError("harness defect")

    monkeypatch.setattr(output_checks, "_check_computation", broken)
    with capture_logs() as logs:
        verdict = output_checks.check_computation(reply_text="{}", results=[])
    assert verdict.ok is False and verdict.reason == "bad_reply"
    assert [(e["event"], e["error"]) for e in logs] == [
        ("query.check_computation.fault", "KeyError")
    ]


def test_review_si005_failed_build_logs_its_cause(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from structlog.testing import capture_logs

    monkeypatch.setitem(stores._SHEET_STATEMENTS, "insert", "INSERT INTO nowhere VALUES (?)")
    with capture_logs() as logs, pytest.raises(SheetsRefused):
        build_sheets([table()], tmp_root=tmp_path)
    assert [e["event"] for e in logs] == ["stores.build_sheets.failed"]
    assert logs[0]["error"].endswith("Exception") or logs[0]["error"].endswith("Error")


def test_review_te004_a_sheet_handle_holds_only_its_own_company(db0: Path, tmp_path: Path) -> None:
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    c1 = tools.open_sheets(scoped(db0, "c1"), tmp_root=tmp_path / "a")
    c2 = tools.open_sheets(scoped(db0, "c2"), tmp_root=tmp_path / "b")
    c1_ids = {row[0] for row in c1.list_tables()}
    c2_ids = {row[0] for row in c2.list_tables()}
    assert c1_ids and all(i.startswith("c1-") for i in c1_ids)
    assert c2_ids and all(i.startswith("c2-") for i in c2_ids)
    theirs = sorted(c2_ids)[0]
    # Another company's table, named through c1's handle, is refused and returns no rows.
    refused = compute(c1, op="sum", table=theirs, column="revenue_minor")
    assert refused.status == "error" and refused.source is None
    assert compute(c2, op="sum", table=theirs, column="revenue_minor").status == "ok"
    assert c1.rows(theirs, "0000-00", "9999-99") == []
