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
import re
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
