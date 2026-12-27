"""DEPLOYMENT.md's credential rotation table lists every secret in .env.example (#101).

Both files are rendered with plain Jinja over the flag combinations that change the
secret set; a secret added to one file and not the other fails here.
"""

from __future__ import annotations

import itertools
import re
from pathlib import Path

import jinja2
import pytest

ROOT = Path(__file__).resolve().parents[3]
ENV_EXAMPLE = ROOT / "template" / "_scaffold" / ".env.example.jinja"
DEPLOYMENT = ROOT / "template" / "DEPLOYMENT.md.jinja"

# A variable whose value grants access: an uncommented NAME= line ending in one of these.
_SECRET_LINE = re.compile(r"^([A-Z][A-Z0-9_]*(?:_KEY|_SECRET|_TOKEN))=", re.M)
_TABLE_ROW = re.compile(r"^\| `([A-Z][A-Z0-9_]*)` \|", re.M)


def _variants():
    for chat, topology, ts in itertools.product(
        ["lg_agent", "adk_agent", "both", "none"],
        ["single_service", "split_service"],
        [False, True],
    ):
        yield {
            "primary_chat_agent": chat,
            "frontend_backend_topology": topology,
            "has_typescript": ts,
            "ts_agent_framework": "vercel_ai_sdk" if ts else "none",
        }


def _render(path: Path, context: dict) -> str:
    env = jinja2.Environment(undefined=jinja2.ChainableUndefined, keep_trailing_newline=True)
    return env.from_string(path.read_text()).render(**context)


def _rotation_section(text: str) -> str:
    m = re.search(r"^## Credential rotation\n(.*?)(?=^## |\Z)", text, re.M | re.S)
    assert m, "DEPLOYMENT.md has no '## Credential rotation' section"
    return m.group(1)


def _secrets(text: str) -> set[str]:
    return set(_SECRET_LINE.findall(text))


def _table(text: str) -> set[str]:
    return set(_TABLE_ROW.findall(_rotation_section(text)))


@pytest.mark.parametrize("context", list(_variants()), ids=lambda c: "-".join(map(str, c.values())))
def test_table_matches_env_example(context: dict) -> None:
    secrets = _secrets(_render(ENV_EXAMPLE, context))
    table = _table(_render(DEPLOYMENT, context))
    assert secrets, "no secret found in .env.example: the pattern no longer matches"
    assert table == secrets, (
        f"missing from the table: {sorted(secrets - table)}; "
        f"in the table but not in .env.example: {sorted(table - secrets)}"
    )


def test_teeth_a_new_secret_without_a_row_fails() -> None:
    context = next(_variants())
    env_text = _render(ENV_EXAMPLE, context) + "\nNEW_SERVICE_TOKEN=\n"
    assert _secrets(env_text) - _table(_render(DEPLOYMENT, context)) == {"NEW_SERVICE_TOKEN"}
