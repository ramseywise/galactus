"""Every settings class the template ships hides input values in validation errors.

Settings classes read a shared `.env` that holds secrets. Pydantic's ValidationError
prints each rejected input value by default, so one bad or unexpected key put live
secret values into pytest output (recorded in the ml-serving plan, A4). With
`hide_input_in_errors=True` the error names the field and never echoes the value.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from pydantic import ValidationError

REPO = Path(__file__).resolve().parents[3]
SCAFFOLD = REPO / "template" / "_scaffold"
CALL = re.compile(r"SettingsConfigDict\(")


def _calls(text: str) -> list[str]:
    """Each `SettingsConfigDict(...)` call's argument text, skipping prose mentions in backticks."""
    out = []
    for m in CALL.finditer(text):
        if m.start() > 0 and text[m.start() - 1] == "`":
            continue
        depth, i = 0, m.end() - 1
        while i < len(text):
            depth += {"(": 1, ")": -1}.get(text[i], 0)
            if depth == 0:
                break
            i += 1
        out.append(text[m.end() : i])
    return out


def _settings_files() -> list[Path]:
    return sorted(
        p
        for p in SCAFFOLD.rglob("*")
        if p.is_file()
        and p.suffix in {".py", ".jinja"}
        and "SettingsConfigDict(" in p.read_text(errors="ignore")
    )


def test_scan_finds_the_settings_classes() -> None:
    # Guards against a scan that silently matches nothing and passes.
    assert len(_settings_files()) >= 8


@pytest.mark.parametrize("path", _settings_files(), ids=lambda p: str(p.relative_to(SCAFFOLD)))
def test_every_settings_config_hides_inputs(path: Path) -> None:
    calls = _calls(path.read_text())
    assert calls, f"{path}: mentions SettingsConfigDict( but no call was parsed"
    missing = [c for c in calls if not re.search(r"hide_input_in_errors\s*=\s*True", c)]
    assert missing == [], f"{path}: SettingsConfigDict without hide_input_in_errors=True"


def test_validation_error_does_not_echo_the_value(monkeypatch: pytest.MonkeyPatch) -> None:
    from ml.config import MLSettings

    secret = "sk-not-a-real-key-but-shaped-like-one-1234567890"
    monkeypatch.setenv("ML_RANDOM_SEED", secret)
    with pytest.raises(ValidationError) as err:
        MLSettings(_env_file=None)
    assert "random_seed" in str(err.value)
    assert secret not in str(err.value)
