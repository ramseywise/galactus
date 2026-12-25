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
