"""include_idempotency is opt-in and declared as the #78 plan (step 9) says."""

from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]
COPIER = yaml.safe_load((ROOT / "copier.yaml").read_text())
SCAFFOLD = ROOT / "template/_scaffold/{{ py_project_root }}"


def _tasks() -> list[str]:
    return [t for t in COPIER["_tasks"] if isinstance(t, str)]


def _task() -> str:
    found = [t for t in _tasks() if "include_idempotency" in t]
    assert len(found) == 1
    return found[0]


def test_flag_is_off_by_default_and_not_asked():
    q = COPIER["include_idempotency"]
    assert q["type"] == "bool" and q["default"] is False and q["when"] is False


def test_validator_needs_the_spend_module_trigger():
    v = COPIER["include_idempotency"]["validator"]
    for needle in ("has_chat_app", "has_python", "scaffold_full_project"):
        assert needle in v


def test_flag_is_declared_after_has_chat_app_which_its_validator_reads():
    keys = list(COPIER)
    assert keys.index("include_idempotency") > keys.index("has_chat_app")


def test_removal_task_names_both_paths_and_one_rm_rf():
    t = _task()
    assert "/idempotency " in t and "/tests/unit/idempotency" in t
    assert t.count("rm -rf") == 1


def test_removal_task_precedes_the_ai_source_root_copy():
    tasks = _tasks()
    removal = next(i for i, t in enumerate(tasks) if "include_idempotency" in t)
    copy = next(i for i, t in enumerate(tasks) if "cp -R" in t and "ai_source_root ~ '/. '" in t)
    assert removal < copy


def test_exclude_has_no_idempotency_entry():
    assert not [e for e in COPIER["_exclude"] if "idempoten" in str(e)]


def test_module_shares_the_spend_database_and_never_fails_open():
    src = (SCAFFOLD / "{{ ai_source_root }}/idempotency/claims.py").read_text()
    assert "from spend.ledger import db_path" in src
    assert "except ClaimRefused:\n        return" not in src
    # no model client in a module that sits beside a paid call
    assert "anthropic" not in src


def test_env_example_documents_the_variables_only_under_the_flag():
    text = (ROOT / "template/_scaffold/.env.example.jinja").read_text()
    start = text.index("{%- if include_idempotency %}")
    block = text[start : text.index("{%- endif %}", start)]
    for name in ("IDEMPOTENCY_STALE_S", "IDEMPOTENCY_WAIT_S", "IDEMPOTENCY_DONE_TTL_S"):
        assert name in block
        assert text.count(name) == 1
