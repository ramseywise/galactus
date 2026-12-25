"""Text test for promptfoo.config.yaml.jinja. The config is never run here (needs npx and a
live /chat server); this only checks its shape and that every assert type is a documented one."""

from __future__ import annotations

import re
from pathlib import Path

import yaml

CONFIG = Path(__file__).resolve().parents[3] / "template/_scaffold/promptfoo.config.yaml.jinja"

# promptfoo's documented deterministic and model-graded assert types used or plausible here.
DOCUMENTED_TYPES = {
    "contains",
    "not-contains",
    "contains-any",
    "contains-all",
    "icontains",
    "equals",
    "regex",
    "is-json",
    "latency",
    "cost",
    "llm-rubric",
    "similar",
    "factuality",
    "javascript",
    "python",
}


def _load() -> dict:
    text = CONFIG.read_text(encoding="utf-8")
    text = re.sub(r"\{%-?\s*raw\s*-?%\}|\{%-?\s*endraw\s*-?%\}", "", text)
    text = re.sub(r"\{%.*?%\}", "", text, flags=re.S)
    text = re.sub(r'"\{\{\s*project_name\s*\}\}', '"project', text)
    return yaml.safe_load(text)


def test_three_tests_each_with_positive_and_negative_assert() -> None:
    tests = _load()["tests"]
    assert len(tests) == 3
    for t in tests:
        types = [a["type"] for a in t["assert"]]
        assert "contains" in types
        assert "not-contains" in types


def test_has_rubric_and_latency() -> None:
    types = [a["type"] for t in _load()["tests"] for a in t["assert"]]
    assert "llm-rubric" in types
    assert "latency" in types


def test_assert_types_are_documented() -> None:
    used = {a["type"] for t in _load()["tests"] for a in t["assert"]}
    assert used <= DOCUMENTED_TYPES, used - DOCUMENTED_TYPES


def test_rubric_grader_is_not_openai() -> None:
    provider = _load()["defaultTest"]["options"]["provider"]
    assert provider.startswith("anthropic:")


def test_header_says_never_run() -> None:
    text = CONFIG.read_text(encoding="utf-8")
    assert "NOT RUN by any repo test" in text
    assert "never been run against a model" in text
