"""`--render-test` with no runnable copier is a failure, not a skipped pass."""

from __future__ import annotations

import subprocess

import validate_paths


def test_missing_copier_is_an_error(monkeypatch):
    def no_copier(*args, **kwargs):
        raise FileNotFoundError("copier")

    monkeypatch.setattr(subprocess, "run", no_copier)
    findings = validate_paths.run_render_tests()

    assert [f["type"] for f in findings] == ["RENDER_SKIP"]
    assert findings[0]["severity"] == "ERROR"
