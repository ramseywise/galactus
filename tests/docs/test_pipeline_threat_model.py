"""Checks that the proof citations in docs/pipeline-threat-model.md exist and were removal-checked."""

from __future__ import annotations

import ast
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
DOC = REPO_ROOT / "docs" / "pipeline-threat-model.md"
NOTES_PATH = ".claude/notes/pipeline-threat-model-gaps.md"


def _section(text: str, heading: str) -> str:
    m = re.search(rf"^## {re.escape(heading)}\s*$(.*?)(?=^## |\Z)", text, re.S | re.M)
    assert m, f"no section {heading!r}"
    return m.group(1)


def _cells(line: str) -> list[str]:
    inner = line.strip().strip("|").replace("\\|", "\x00")
    return [c.strip().replace("\x00", "|") for c in inner.split("|")]


def _rows() -> list[tuple[str, str, str]]:
    rows = []
    for line in _section(DOC.read_text(encoding="utf-8"), "Boundary table").splitlines():
        if not line.startswith("|"):
            continue
        cells = _cells(line)
        if len(cells) == 3 and cells[1] in {"code", "hook", "declared", "prose"}:
            rows.append((cells[0], cells[1], cells[2]))
    return rows


def _enforced():
    return [r for r in _rows() if r[1] in {"code", "hook"}]


def _python_ids(proof: str) -> list[str]:
    return re.findall(r"`([^`\s]+::[A-Za-z0-9_]+)`", proof)


def test_parse_floor():
    rows = _rows()
    assert len([r for r in rows if r[1] in {"code", "hook"}]) >= 8
    assert len([r for r in rows if r[1] in {"declared", "prose"}]) >= 5


def test_code_rows_cite_functions_that_exist():
    for name, cls, proof in _enforced():
        if cls != "code":
            continue
        ids = _python_ids(proof)
        assert ids, f"{name}: empty proof"
        for cid in ids:
            path, func = cid.split("::")
            tree = ast.parse((REPO_ROOT / path).read_text(encoding="utf-8"))
            names = {
                n.name
                for n in ast.walk(tree)
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
            }
            assert func in names, f"{name}: {cid} not defined"


def test_hook_rows_cite_a_quoted_case_label():
    for name, cls, proof in _enforced():
        if cls != "hook":
            continue
        m = re.match(r"`([^`]+\.sh)`\s+\"(.+)\"\s*$", proof)
        assert m, f"{name}: proof not in path + quoted label form"
        lines = (REPO_ROOT / m.group(1)).read_text(encoding="utf-8").splitlines()
        needle = f'"{m.group(2)}"'
        assert any(needle in ln and not ln.lstrip().startswith("#") for ln in lines), (
            f"{name}: label {needle} not found"
        )


def test_enforced_rows_have_a_proof_and_a_removal_line_per_id():
    removal = _section(DOC.read_text(encoding="utf-8"), "Removal check")
    lines = [ln for ln in removal.splitlines() if ln.strip().startswith("-")]
    for name, cls, proof in _enforced():
        assert proof.strip() and proof.strip() != "none", f"{name}: empty proof"
        if cls == "code":
            ids = _python_ids(proof)
        else:
            m = re.match(r"`[^`]+\.sh`\s+\"(.+)\"\s*$", proof)
            ids = [m.group(1)] if m else []
        assert ids, f"{name}: no citable id"
        for cid in ids:
            hits = [ln for ln in lines if cid in ln]
            assert hits, f"{name}: no removal line for {cid}"
            ok = False
            for ln in hits:
                date = re.search(r"\b\d{4}-\d{2}-\d{2}\b", ln)
                code = re.search(r"exit (\d+)", ln)
                if date and code and int(code.group(1)) != 0 and re.search(r"FAILED|FAIL ", ln):
                    ok = True
            assert ok, (
                f"{name}: removal line for {cid} lacks date, non-zero exit or failure summary"
            )


def test_doc_names_the_private_notes():
    assert NOTES_PATH in DOC.read_text(encoding="utf-8")


def test_gap_section_has_one_line_per_declared_or_prose_row():
    gap = _section(DOC.read_text(encoding="utf-8"), "Gap list")
    gap_rows = [
        _cells(ln)
        for ln in gap.splitlines()
        if ln.startswith("|") and _cells(ln)[1:2] and _cells(ln)[1] in {"declared", "prose"}
    ]
    expected = [r[0] for r in _rows() if r[1] in {"declared", "prose"}]
    assert [g[0] for g in gap_rows] == expected
