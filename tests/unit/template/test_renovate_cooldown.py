"""The scaffold's Renovate config waits out a release-age cooldown (#74.4).

A fresh malicious release is usually yanked within days, so updates younger than the
cooldown are not proposed. Model-provider SDKs get a shorter age so a security fix is
not held for a week.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

RENOVATE = Path(__file__).resolve().parents[3] / "template" / "_scaffold" / "renovate.json"


def _config() -> dict:
    return json.loads(RENOVATE.read_text())


def test_minimum_release_age_is_set() -> None:
    age = _config().get("minimumReleaseAge")
    assert age, "renovate.json needs a top-level minimumReleaseAge"
    assert re.fullmatch(r"\d+ (hours?|days?)", age), age


def test_model_provider_sdks_have_a_shorter_age_with_override_note() -> None:
    rules = [r for r in _config()["packageRules"] if "anthropic" in r.get("matchPackageNames", [])]
    assert rules, "no packageRule covers the anthropic SDK"
    rule = rules[0]
    assert rule.get("minimumReleaseAge"), "provider rule needs its own minimumReleaseAge"
    assert "manual override" in rule.get("description", "")
