"""include_url_fetch keeps the safe fetch (core/outbound) without the ETL core (#78, S3)."""

from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]
COPIER = yaml.safe_load((ROOT / "copier.yaml").read_text())
TASKS = [t for t in COPIER["_tasks"] if isinstance(t, str)]

REMOVED_WITH_FLAG = (
    "/core/pipelines ", "/core/research ", "/core/retrieval ", "/core/sources ", "/core/migrations ",
)  # fmt: skip
KEPT_WITH_FLAG = ("/core/outbound", "tests/unit/outbound", "tests/unit/agents/test_approval_bridge.py")


def _core_task() -> str:
    found = [t for t in TASKS if "include_core_etl or (not scaffold_full_project)" in t]
    assert len(found) == 1
    return found[0]


def test_flag_is_off_by_default_and_not_asked():
    q = COPIER["include_url_fetch"]
    assert q["type"] == "bool" and q["default"] is False and q["when"] is False


def test_flag_is_declared_after_include_core_etl():
    keys = list(COPIER)
    assert keys.index("include_url_fetch") > keys.index("include_core_etl")


def test_validator_names_the_python_requirement():
    v = COPIER["include_url_fetch"]["validator"]
    assert "has_python" in v and "scaffold_full_project" in v


def test_flag_branch_removes_the_etl_packages_and_never_names_outbound():
    t = _core_task()
    flag_branch = t.split("if include_url_fetch else")[0]
    for path in REMOVED_WITH_FLAG:
        assert path in flag_branch, path
    for path in KEPT_WITH_FLAG:
        assert path not in flag_branch, f"{path} would be removed with the flag on"


def test_default_branch_still_removes_core_and_the_outbound_tests_whole():
    t = _core_task()
    default_branch = t.split("if include_url_fetch else")[1]
    for path in ("/core ", "tests/unit/outbound ", "tests/unit/agents/test_approval_bridge.py "):
        assert path in default_branch, path


def test_the_etl_tests_go_in_both_branches():
    t = _core_task()
    after = t.split("test_approval_bridge.py ') ) ~", 1)[1]
    for path in ("tests/unit/core ", "tests/unit/sources ", "tests/unit/retrieval ", "tests/unit/migrations"):
        assert path in after, path


def test_core_copy_task_runs_for_the_flag_too():
    copy = [t for t in TASKS if "cp -R" in t and "/core/. " in t]
    assert len(copy) == 1
    assert "include_core_etl or include_url_fetch" in copy[0]


def test_removal_task_precedes_the_core_copy():
    removal = next(i for i, t in enumerate(TASKS) if "include_core_etl or (not scaffold_full_project)" in t)
    copy = next(i for i, t in enumerate(TASKS) if "cp -R" in t and "/core/. " in t)
    assert removal < copy


def test_exclude_has_no_fetch_entry():
    assert not [e for e in COPIER["_exclude"] if "outbound" in str(e)]


def test_httpx_and_httpcore_are_both_declared_for_the_flag():
    text = (ROOT / "template/_scaffold/pyproject.toml.jinja").read_text()
    assert '"httpx>=' in text
    start = text.index("{%- if include_core_etl or include_url_fetch %}")
    block = text[start : text.index("{%- endif %}", start)]
    assert '"httpcore>=' in block


def test_one_named_test_refuses_a_redirect_to_an_internal_address():
    scaffold = ROOT / "template/_scaffold/{{ py_project_root }}/tests/unit/outbound"
    text = (scaffold / "test_outbound_fetch.py").read_text()
    assert "def test_redirect_to_a_name_that_now_resolves_private" in text
    assert "def test_hostile_redirects_never_connect_a_second_time" in text
    assert "10.0.0.1" in text
