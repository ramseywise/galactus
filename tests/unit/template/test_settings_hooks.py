"""The template's .claude/settings.json registers each hook where it can do its job.

A guard that calls lib.sh's `block` (exit 2) exists to stop a tool call. Under
PostToolUse it runs after the call and stops nothing, which is how risky_git_guard.sh
and branch_guard.sh shipped to every generated project firing after the damage.
These tests render settings.json.jinja over the variables it branches on and check
every registered script against that rule.
"""

from __future__ import annotations

import itertools
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import jinja2
import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
TEMPLATE_CLAUDE = REPO_ROOT / "template" / ".claude"
SETTINGS = TEMPLATE_CLAUDE / "settings.json.jinja"
HOOKS = TEMPLATE_CLAUDE / "hooks"

_SCRIPT = re.compile(r"\.claude/hooks/([\w.-]+\.sh)")
_CALLS_BLOCK = re.compile(r"^\s*block\b|[;&|]\s*block\b", re.MULTILINE)


def _variants():
    for profile, flag, full_ts in itertools.product(
        ["guarded", "independent"], [False, True], [False, True]
    ):
        yield {
            "agent_config_profile": profile,
            "enable_macos_notifications": flag,
            "enable_structure_guard": flag,
            "expensive_command_patterns": "anthropic|openai" if flag else "",
            "scaffold_full_project": full_ts,
            "has_typescript": full_ts,
            "primary_backend_language": "typescript" if full_ts else "python",
            "ts_project_root": "frontend",
            "eval_root": "evals",
        }


def _render(context: dict) -> dict:
    env = jinja2.Environment(undefined=jinja2.StrictUndefined, keep_trailing_newline=True)
    return json.loads(env.from_string(SETTINGS.read_text()).render(**context))


def _hook_source(script: str) -> str:
    for candidate in (HOOKS / script, HOOKS / f"{script}.jinja"):
        if candidate.exists():
            return candidate.read_text()
    raise AssertionError(f"settings.json.jinja registers {script}, which is not in {HOOKS}")


def _registrations(settings: dict):
    for event, groups in settings["hooks"].items():
        for group in groups:
            for hook in group["hooks"]:
                for script in _SCRIPT.findall(hook.get("command", "")):
                    yield event, script


@pytest.mark.parametrize("context", list(_variants()), ids=lambda c: str(sorted(c.items())))
def test_blocking_guards_are_not_registered_after_the_tool_runs(context: dict) -> None:
    misplaced = sorted(
        script
        for event, script in _registrations(_render(context))
        if event == "PostToolUse" and _CALLS_BLOCK.search(_hook_source(script))
    )
    assert misplaced == [], f"guards that call `block` registered under PostToolUse: {misplaced}"


def test_git_guards_run_before_bash() -> None:
    settings = _render(next(iter(_variants())))
    pre_bash = {
        script
        for group in settings["hooks"]["PreToolUse"]
        if group.get("matcher") == "Bash"
        for hook in group["hooks"]
        for script in _SCRIPT.findall(hook["command"])
    }
    assert {"risky_git_guard.sh", "branch_guard.sh"} <= pre_bash


@pytest.mark.parametrize("context", list(_variants()), ids=lambda c: str(sorted(c.items())))
def test_inline_hooks_read_the_stdin_payload_not_env(context: dict) -> None:
    """Claude Code sends the payload on stdin; CLAUDE_TOOL_INPUT / _RESPONSE / _NAME
    are not set, so an inline hook reading them sees nothing."""
    commands = [
        hook.get("command", "")
        for groups in _render(context)["hooks"].values()
        for group in groups
        for hook in group["hooks"]
    ]
    assert [c for c in commands if "CLAUDE_TOOL_" in c] == []
    assert "${CLAUDE_TOOL_NAME" not in (HOOKS / "structure_guard.sh.jinja").read_text()


def _friction_command() -> str:
    context = next(iter(_variants()))
    for group in _render(context)["hooks"]["PostToolUse"]:
        for hook in group["hooks"]:
            if "friction-log" in hook.get("command", ""):
                return hook["command"]
    raise AssertionError("friction-log hook not found")


@pytest.mark.skipif(shutil.which("jq") is None, reason="needs jq")
@pytest.mark.parametrize(
    ("tool_response", "logged_rc"),
    [
        ("Exit code 3\nboom", "3"),  # failed call: docs say tool_response is the error text
        ({"stdout": "ok", "stderr": "", "interrupted": False, "isImage": False}, None),
    ],
)
def test_friction_log_reads_documented_bash_payload(
    tmp_path: Path, tool_response: object, logged_rc: str | None
) -> None:
    """Bash's tool_response has stdout/stderr/interrupted/isImage and no exit-code
    field (code.claude.com/docs/en/hooks); the old command read `.exitCode`, which never
    exists, so it logged nothing."""
    payload = json.dumps({"tool_input": {"command": "false"}, "tool_response": tool_response})
    subprocess.run(
        ["bash", "-c", _friction_command()], input=payload, text=True, cwd=tmp_path, check=True
    )
    log = tmp_path / ".claude" / "friction-log.jsonl"
    if logged_rc is None:
        assert not log.exists()
    else:
        assert json.loads(log.read_text())["rc"] == logged_rc


def test_notification_hook_reads_top_level_duration_ms() -> None:
    context = next(c for c in _variants() if c["enable_macos_notifications"])
    commands = [
        h.get("command", "")
        for groups in _render(context)["hooks"].values()
        for g in groups
        for h in g["hooks"]
    ]
    notify = [c for c in commands if "Tests finished" in c]
    assert notify and all(".duration_ms" in c and "tool_response.duration" not in c for c in notify)


def test_repo_settings_registers_only_existing_executable_hooks() -> None:
    """galactus's own .claude/settings.json: a registered hook that is missing or not
    executable fails silently at runtime, so check it here."""
    settings = json.loads((REPO_ROOT / ".claude" / "settings.json").read_text())
    root_hooks = REPO_ROOT / ".claude" / "hooks"
    registered = sorted({script for _, script in _registrations(settings)})
    assert registered, "no hooks registered in .claude/settings.json"
    broken = [
        s
        for s in registered
        if not (root_hooks / s).is_file() or not os.access(root_hooks / s, os.X_OK)
    ]
    assert broken == [], f"registered but missing or not executable: {broken}"


@pytest.mark.parametrize("context", list(_variants()), ids=lambda c: str(sorted(c.items())))
def test_allow_list_does_not_cover_hooks_settings_or_any_uv_run(context: dict) -> None:
    """`Bash(uv run *)` allowed `uv run python -c ...`, i.e. any code; `Edit/Write(.claude/**)`
    allowed an agent to rewrite the hooks and settings that guard it (P6)."""
    allow = _render(context)["permissions"]["allow"]
    assert "Bash(uv run *)" not in allow
    assert not [a for a in allow if a.startswith("Bash(uv run python")]
    too_broad = [a for a in allow if a in {"Edit(.claude/**)", "Write(.claude/**)"}]
    assert too_broad == []
    covers_guards = [a for a in allow if re.match(r"(Edit|Write)\(\.claude/(hooks|settings)", a)]
    assert covers_guards == []


def test_repo_settings_guards_and_egress_rules() -> None:
    """galactus's own settings: the three guards CLAUDE.md names are registered by the
    shell test; here, egress from Bash is denied or asked, never silently allowed."""
    perms = json.loads((REPO_ROOT / ".claude" / "settings.json").read_text())["permissions"]
    deny, ask = set(perms.get("deny", [])), set(perms.get("ask", []))
    assert {"Bash(wget *)", "Bash(nc *)", "Bash(gh api -X *)", "Bash(gh api * -X *)"} <= deny
    assert "Bash(curl *)" in ask | deny
    assert perms.get("allow", []) == []


def test_repo_settings_deny_file_tool_writes_to_git_hooks_and_config() -> None:
    """A worktree's hooks and config live in the shared common dir, outside the worktree.
    Probed 2026-12-28 on Claude Code 2.1.358 (agent-safety.md, Protected paths): in auto mode
    the write goes through unless an absolute-glob `Edit(//**/...)` rule denies it; the
    cwd-relative form `Edit(**/.git/hooks/**)` does not match a path outside the cwd, so it
    must not be the only entry. This is a regression guard; the probe is the proof."""
    deny = set(
        json.loads((REPO_ROOT / ".claude" / "settings.json").read_text())["permissions"]["deny"]
    )
    assert {"Edit(//**/.git/hooks/**)", "Edit(//**/.git/config)"} <= deny


def test_guarded_profile_denies_self_edit_of_hooks_and_settings() -> None:
    """`Edit/Write(.claude/**)` is allowed; deny wins over allow, so these entries are
    what stop a guarded agent from rewriting the hooks and settings that guard it."""
    context = next(c for c in _variants() if c["agent_config_profile"] == "guarded")
    deny = set(_render(context)["permissions"]["deny"])
    for tool in ("Edit", "Write"):
        assert f"{tool}(.claude/settings*.json)" in deny
        assert f"{tool}(.claude/hooks/**)" in deny


@pytest.mark.skipif(shutil.which("jq") is None, reason="needs jq")
@pytest.mark.parametrize(
    ("payload", "rc"),
    [
        ({"tool_name": "Write", "tool_input": {"file_path": "evals/runners/x.py"}}, 2),
        ({"tool_name": "MultiEdit", "tool_input": {"file_path": "evals/runners/x.py"}}, 2),
        ({"tool_name": "Bash", "tool_input": {"command": "mkdir evals/services"}}, 2),
        ({"tool_name": "Write", "tool_input": {"file_path": "evals/cases/x.py"}}, 0),
    ],
)
def test_structure_guard_reads_tool_name_from_stdin(tmp_path: Path, payload: dict, rc: int) -> None:
    """CLAUDE_TOOL_NAME is never set; the guard used to branch on it and so never ran."""
    env = jinja2.Environment(undefined=jinja2.StrictUndefined, keep_trailing_newline=True)
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    (hooks / "structure_guard.sh").write_text(
        env.from_string((HOOKS / "structure_guard.sh.jinja").read_text()).render(
            eval_root="evals", eval_allowed_dirs="cases pipelines"
        )
    )
    shutil.copy(REPO_ROOT / ".claude" / "hooks" / "lib.sh", hooks / "lib.sh")
    result = subprocess.run(
        ["bash", str(hooks / "structure_guard.sh")],
        input=json.dumps(payload),
        text=True,
        capture_output=True,
        cwd=tmp_path,
        env={
            "PATH": os.environ["PATH"],
            "HOME": str(tmp_path),
            "CLAUDE_TELEMETRY_DIR": str(tmp_path),
        },
    )
    assert result.returncode == rc, result.stderr
