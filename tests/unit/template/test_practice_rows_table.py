"""DEPLOYMENT.md lists the five practice-checklist rows, one per capability (#78).

Plain-Jinja render over the flag combinations: a row appears iff its flag is on, every
evidence path in the table exists in the scaffold, and both skills name all five row ids.
A row whose capability has not landed yet is `xfail(strict)`: it flips to a pass in the
step that adds the capability, and strict makes a forgotten flip fail the run.
"""

from __future__ import annotations

import re
from pathlib import Path

import jinja2
import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
DEPLOYMENT = ROOT / "template" / "DEPLOYMENT.md.jinja"
COPIER = ROOT / "copier.yaml"
SKILLS = ROOT / "template" / ".claude" / "skills"
PY_SCAFFOLD = ROOT / "template" / "_scaffold" / "{{ py_project_root }}"
AI_ROOT = "{{ ai_source_root }}"

ROW_IDS = ["R1", "S3", "M1/R3", "A3", "D4/T2"]

# row id -> (context that turns it on, the copier flag it needs declared)
_CHAT = {"has_chat_app": True, "primary_chat_agent": "lg_agent"}
APPLIES = {
    "R1": ({**_CHAT, "include_idempotency": True}, "include_idempotency"),
    "S3": ({"include_url_fetch": True}, "include_url_fetch"),
    "M1/R3": (_CHAT, "has_chat_app"),
    "A3": (_CHAT, "has_chat_app"),
    "D4/T2": (_CHAT, "has_chat_app"),
}

_SECTION = re.compile(r"^## Practice checklist rows\n(.*?)(?=^## |\Z)", re.M | re.S)
_ROW = re.compile(r"^\| ([A-Z0-9/]+) \| .*? \| .*? \| (.*) \|$", re.M)
_PATH = re.compile(r"`([^`]+)`")


def _render(context: dict) -> str:
    env = jinja2.Environment(undefined=jinja2.ChainableUndefined, keep_trailing_newline=True)
    ctx = {"ai_source_root": AI_ROOT, "py_project_root": "PYROOT", **context}
    return env.from_string(DEPLOYMENT.read_text()).render(**ctx)


def _rows(text: str) -> dict[str, list[str]]:
    m = _SECTION.search(text)
    assert m, "DEPLOYMENT.md has no '## Practice checklist rows' section"
    return {
        rid: _PATH.findall(evidence)
        for rid, evidence in _ROW.findall(m.group(1))
        if rid != "Row"
    }


def _declared_flags() -> set[str]:
    return set(yaml.safe_load(COPIER.read_text()))


def _evidence_exists(path: str) -> bool:
    base = PY_SCAFFOLD / path.removeprefix("PYROOT/")
    return base.exists() or base.with_name(base.name + ".jinja").exists()


def _pending(row: str, reason: str):
    return pytest.param(row, marks=pytest.mark.xfail(strict=True, reason=reason), id=row)


def _row_params(pending: dict[str, str]):
    return [_pending(r, pending[r]) if r in pending else pytest.param(r, id=r) for r in ROW_IDS]


# Checks that cannot pass until the capability lands. Each of steps 7-9 removes its entries.
PENDING_RENDER: dict[str, str] = {}
PENDING_FLAG: dict[str, str] = {}
PENDING_EVIDENCE: dict[str, str] = {}


@pytest.mark.parametrize("row", _row_params(PENDING_RENDER))
def test_row_renders_iff_its_flag_is_on(row: str) -> None:
    on, _flag = APPLIES[row]
    assert row in _rows(_render(on)), f"{row} missing when its flag is on"
    assert row not in _rows(_render({})), f"{row} rendered with every flag off"


@pytest.mark.parametrize("row", _row_params(PENDING_FLAG))
def test_row_flag_is_declared_in_copier(row: str) -> None:
    assert APPLIES[row][1] in _declared_flags()


@pytest.mark.parametrize("row", _row_params(PENDING_EVIDENCE))
def test_row_evidence_paths_exist_in_the_scaffold(row: str) -> None:
    on, _flag = APPLIES[row]
    paths = _rows(_render(on))[row]
    assert paths, f"{row} names no evidence"
    missing = [p for p in paths if not _evidence_exists(p)]
    assert not missing, f"{row} evidence not in the scaffold: {missing}"


def test_exactly_the_five_rows_and_nothing_else_can_render() -> None:
    everything = {
        **_CHAT,
        "include_idempotency": True,
        "include_url_fetch": True,
        "include_mcp_server": True,
    }
    assert set(_rows(_render(everything))) <= set(ROW_IDS)


_NOT_SHIPPED = "H4 surface parity is deliberately not shipped"


@pytest.mark.parametrize("ctx", [{}, _CHAT], ids=["default", "chat"])
def test_h4_is_documented_as_not_shipped(ctx: dict) -> None:
    assert _NOT_SHIPPED in _render(ctx)
    everything = {
        **_CHAT,
        "include_idempotency": True,
        "include_url_fetch": True,
        "include_mcp_server": True,
    }
    assert "H4" not in _rows(_render(everything))


def test_adk_projects_render_the_spend_row_as_partial() -> None:
    text = _rows_text({**_CHAT, "primary_chat_agent": "adk_agent"})
    assert "partial" in text["M1/R3"]
    assert "partial" not in _rows_text(_CHAT)["M1/R3"]


def _rows_text(context: dict) -> dict[str, str]:
    m = _SECTION.search(_render(context))
    assert m
    return {r.group(1): r.group(0) for r in re.finditer(r"^\| ([A-Z0-9/]+) \|.*$", m.group(1), re.M)}


def test_teeth_a_row_with_a_missing_evidence_path_fails() -> None:
    assert not _evidence_exists(f"PYROOT/{AI_ROOT}/spend/does_not_exist.py")
    assert _evidence_exists(f"PYROOT/{AI_ROOT}/spend/ledger.py")


@pytest.mark.parametrize("skill", ["deploy-check", "gate-check"])
def test_skills_name_all_five_row_ids(skill: str) -> None:
    text = (SKILLS / skill / "SKILL.md").read_text()
    missing = [r for r in ROW_IDS if r not in text]
    # gate-check names the set in one line; deploy-check names it in step 1b.
    assert not missing, f"{skill} does not name {missing}"
