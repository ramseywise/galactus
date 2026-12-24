"""copier_defaults.resolve: the validator's path table comes from copier.yaml, via Copier.

These tests run Copier's question phase (no render), so they need the dev dependency.
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

import copier_defaults
import pytest
import validate_paths

# The nine values on which the hand-written table (removed 2026-12-23) and Copier agreed.
AGREED_WITH_OLD_LITERAL = {
    "py_project_root": "backend",
    "ai_source_root": "src",
    "ml_source_root": "ml",
    "run_registry_root": "experiments",
    "eval_root": "evals",
    "ts_project_root": "my-project",
    "ts_source_root": "src",
    "adk_agent_dir": "adk_agent",
    "ts_agent_dir": "chat_agent",
}

# The four on which it had drifted: name -> (old literal, what Copier resolves).
# No valid answer set gives the old values. `agent_slug=lg_agent` is reserved, and
# mcp_server_slug shares its source (project_slug) with ts_project_root.
CHANGED_FROM_OLD_LITERAL = {
    "lg_agent_dir": ("lg_agent", "assistant"),
    "mcp_server_slug": ("my-mcp-server", "my-project"),
    "py_mcp_server_slug": ("my-mcp-server", "my-project"),
    "ts_mcp_server_slug": ("my-mcp-server__unchosen_ts", "my-project__unchosen_ts"),
}


def _resolve(**kwargs) -> dict[str, str]:
    return copier_defaults.resolve(
        validate_paths._NAMES, validate_paths.HAPPY_PATH_ANSWERS, **kwargs
    )


def test_derived_defaults_match_the_pinned_values() -> None:
    derived = _resolve()
    assert set(derived) == set(AGREED_WITH_OLD_LITERAL) | set(CHANGED_FROM_OLD_LITERAL)
    assert len(derived) == 13
    assert {name: derived[name] for name in AGREED_WITH_OLD_LITERAL} == AGREED_WITH_OLD_LITERAL
    for name, (old, new) in CHANGED_FROM_OLD_LITERAL.items():
        assert derived[name] == new, name
        assert derived[name] != old, name


def test_validator_table_is_the_derived_one() -> None:
    assert _resolve() == validate_paths.VAR_DEFAULTS


def test_the_old_agent_dir_cannot_be_produced_by_any_answer() -> None:
    answers = {**validate_paths.HAPPY_PATH_ANSWERS, "agent_slug": "lg_agent"}
    with pytest.raises(SystemExit) as exc:
        copier_defaults.resolve(["lg_agent_dir"], answers)
    assert exc.value.code != 0


def test_changed_default_changes_derived_value(tmp_path: Path) -> None:
    text = copier_defaults.COPIER_YAML.read_text()
    old = "run_registry_root:\n  type: str\n  default: experiments\n"
    assert text.count(old) == 1, "copier.yaml no longer declares run_registry_root this way"
    edited = tmp_path / "copier.yaml"
    edited.write_text(text.replace(old, old.replace("experiments", "trials")))

    derived = _resolve(copier_yaml=edited)
    assert derived["run_registry_root"] == "trials"
    assert {k: v for k, v in derived.items() if k != "run_registry_root"} == {
        k: v for k, v in _resolve().items() if k != "run_registry_root"
    }


def test_changed_answer_changes_derived_value() -> None:
    answers = {**validate_paths.HAPPY_PATH_ANSWERS, "mcp_server_language": "typescript"}
    derived = copier_defaults.resolve(["py_mcp_server_slug", "ts_mcp_server_slug"], answers)
    assert derived == {
        "py_mcp_server_slug": "my-project__unchosen_py",
        "ts_mcp_server_slug": "my-project",
    }


# A design.yaml that copier.yaml's discovery-gated defaults do read: a typescript-only
# backend, where the template's own default is python. It is deliberately partial.
DESIGN_YAML = """\
stages:
  discovery: complete
backends:
  python:
    enabled: false
  typescript:
    enabled: true
"""
UNPINNED = {"project_name": "My Project"}


def test_design_yaml_in_cwd_does_not_change_defaults(tmp_path: Path, monkeypatch) -> None:
    expected_table = _resolve()
    (tmp_path / "design.yaml").write_text(DESIGN_YAML)
    shutil.copy(copier_defaults.COPIER_YAML, tmp_path / "copier.yaml")
    monkeypatch.chdir(tmp_path)

    assert _resolve() == expected_table
    # With the backend left unpinned, a design.yaml that was read would flip it.
    assert copier_defaults.resolve(["primary_backend_language"], UNPINNED) == {
        "primary_backend_language": "python"
    }


def _backend_at_destination(root: Path, design_yaml: str | None) -> str:
    """Copier's own answer for the backend, with `design_yaml` (or nothing) at the destination."""
    from copier import Worker

    src, dst = root / "src", root / "dst"
    src.mkdir(parents=True)
    dst.mkdir()
    shutil.copy(copier_defaults.COPIER_YAML, src / "copier.yaml")
    if design_yaml is not None:
        (dst / "design.yaml").write_text(design_yaml)
    with Worker(
        src_path=str(src),
        dst_path=dst,
        data=UNPINNED,
        defaults=True,
        pretend=True,
        unsafe=True,
        quiet=True,
    ) as worker:
        worker._ask()
        return worker.answers.combined["primary_backend_language"]


def test_the_design_yaml_above_is_read_when_it_sits_at_the_destination(tmp_path: Path) -> None:
    """Control for the test above: at Copier's destination the same file is not inert.

    Copier then either seeds the backend from it or, the file being partial, rejects a
    later default. Either way the python default no longer comes out, which is what
    resolving against an empty destination protects.

    The same call runs first against an empty destination and must give python there. So
    an error that has nothing to do with the file (a Copier upgrade, a broken copier.yaml)
    fails this test instead of passing it: only the file may make the difference.
    """
    from copier.errors import UserMessageError

    assert _backend_at_destination(tmp_path / "empty", None) == "python"
    try:
        backend = _backend_at_destination(tmp_path / "designed", DESIGN_YAML)
    except (ValueError, UserMessageError) as exc:
        # Copier 9.19: the partial file leaves a design-gated default empty, and the
        # choice validator rejects it by name.
        assert "Invalid choice" in str(exc), exc
        return
    assert backend != "python"


def test_unknown_name_exits_non_zero(capsys) -> None:
    with pytest.raises(SystemExit) as exc:
        copier_defaults.resolve(["no_such_question"], validate_paths.HAPPY_PATH_ANSWERS)
    assert exc.value.code != 0
    assert "no_such_question" in capsys.readouterr().err


def test_a_broken_private_ask_exits_non_zero_with_a_message(monkeypatch, capsys) -> None:
    """resolve() leans on Copier's private Worker._ask(). If an upgrade removes or breaks
    it, the caller must get exit 2 and a message, not a traceback or a stale table."""
    from copier import Worker

    def gone(self) -> None:
        raise AttributeError("'Worker' object has no attribute '_ask'")

    monkeypatch.setattr(Worker, "_ask", gone)
    with pytest.raises(SystemExit) as exc:
        _resolve()
    assert exc.value.code == 2
    assert "copier could not resolve" in capsys.readouterr().err


def test_equal_derived_values_hide_no_validator_finding(monkeypatch) -> None:
    """ts_project_root, mcp_server_slug and py_mcp_server_slug all resolve to `my-project`.

    The validator compares substituted path strings, so a template entry under one of
    those names can be matched through another (review finding CR-001). No such entry
    exists today. This fails when one appears: the same analysis with the two MCP slugs
    made distinct would then report a finding that the derived table hides.
    """
    assert (
        validate_paths.VAR_DEFAULTS["ts_project_root"]
        == validate_paths.VAR_DEFAULTS["mcp_server_slug"]
        == validate_paths.VAR_DEFAULTS["py_mcp_server_slug"]
    ), "the values no longer collide; this guard can go"
    with_derived = validate_paths.run_static_analysis()

    distinct = {
        **validate_paths.VAR_DEFAULTS,
        "mcp_server_slug": "distinct-mcp-slug",
        "py_mcp_server_slug": "distinct-mcp-slug",
    }
    monkeypatch.setattr(validate_paths, "VAR_DEFAULTS", distinct)
    assert validate_paths.run_static_analysis() == with_derived


def test_missing_copier_exits_non_zero_without_a_fallback(monkeypatch, capsys) -> None:
    monkeypatch.setitem(sys.modules, "copier", None)
    with pytest.raises(SystemExit) as exc:
        _resolve()
    assert exc.value.code != 0
    assert "cannot import copier" in capsys.readouterr().err


def test_resolve_all_splits_asked_from_hidden() -> None:
    values, hidden = copier_defaults.resolve_all({"external_systems": ["slack", "github"]})

    assert set(copier_defaults.resolve(list(values), {})) == set(values)
    assert not {name for name in values if name.startswith("_")}
    assert "now" not in values and "make_secret" not in values
    assert "project_name" in values and "project_name" not in hidden
    assert "py_project_root" in hidden
    assert hidden <= values.keys()
    assert values["external_systems"] == ["slack", "github"]
