"""Slice 2, Step 6: rerun determinism (3 cases). Fixed clock, fake script, read-only store."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
from document_assistant.config import load_config
from document_assistant.gateway import FakeGateway
from document_assistant.query.graph import run_query
from document_assistant.query.session import open_scoped_stores
from document_assistant.records import CompanyScope, GatewayResponse, ToolCall

pytest_plugins = ["da_shared_fixtures"]
pytestmark = pytest.mark.usefixtures("_offline")

QUESTION = "Compare the invoices for 2024-Q3"


def script(ids: list[str], refs: list[str], *, twice: bool = False) -> list[GatewayResponse]:
    def tool(name: str, **arguments: Any) -> GatewayResponse:
        return GatewayResponse(
            text="", tool_call=ToolCall(name=name, arguments=arguments), tokens=1
        )

    reply = GatewayResponse(text=json.dumps({"refs": refs}), tokens=1)
    return [
        tool("find_documents", doc_type="invoice"),
        tool("get_fields", doc_ids=ids, names=["supplier", "total_minor", "currency"]),
        reply,
        *([reply] if twice else []),
    ]


def ids_of(db: Path) -> list[str]:
    handle = open_scoped_stores(db, CompanyScope(company="c1"))
    return [
        r.doc_id for r in handle.find_documents("invoice", "2024-07-01", "2024-09-30").in_period
    ]


def ask(db: Path, gateway_script: list[GatewayResponse]) -> Any:
    handle = open_scoped_stores(db, CompanyScope(company="c1"))
    return run_query(
        QUESTION, load_config(), FakeGateway(gateway_script), handle, clock=lambda: 0.0
    )


def test_case1_same_script_same_result(ingested_seed0: Any) -> None:
    ids = sorted(ids_of(ingested_seed0.db))
    first = ask(ingested_seed0.db, script(ids, ids))
    second = ask(ingested_seed0.db, script(ids, ids))
    assert first.outcome == "answered" and first == second


def test_case2_a_different_script_meets_the_same_checks(ingested_seed0: Any) -> None:
    ids = sorted(ids_of(ingested_seed0.db))
    result = ask(ingested_seed0.db, script(ids, ids[1:], twice=True))
    assert (result.outcome, result.reason) == ("abstained", "missing_documents")
    assert ids[0] in result.detail


def test_case3_a_rerun_leaves_the_store_untouched(ingested_seed0: Any) -> None:
    before = hashlib.sha256(ingested_seed0.db.read_bytes()).hexdigest()
    ids = sorted(ids_of(ingested_seed0.db))
    ask(ingested_seed0.db, script(ids, ids))
    ask(ingested_seed0.db, script(ids, ids[1:], twice=True))
    assert hashlib.sha256(ingested_seed0.db.read_bytes()).hexdigest() == before
