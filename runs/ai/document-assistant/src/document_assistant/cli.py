"""Command line for one question: the top of the layer order.

The operator's `--company` is the session identity. This module alone reads it and turns it
into the `CompanyScope`; the model never sees it (repo contract 3). A missing or blank company,
an unreadable store or a gateway that is not approved refuses (repo contract 6): exit 4.

Exit codes: 0 answered, 2 usage, 3 abstained, 4 refused.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections.abc import Callable, Sequence
from pathlib import Path

import structlog
from pydantic import ValidationError

from document_assistant.config import load_config
from document_assistant.gateway import FakeGateway, Gateway, RealGateway
from document_assistant.query.graph import run_query
from document_assistant.query.session import SessionRefused, open_scoped_stores, sheet_provider
from document_assistant.query.state import QueryResult
from document_assistant.records import CompanyScope, GatewayResponse

__all__ = ["EXIT_ABSTAINED", "EXIT_ANSWERED", "EXIT_REFUSED", "EXIT_USAGE", "main"]

EXIT_ANSWERED, EXIT_USAGE, EXIT_ABSTAINED, EXIT_REFUSED = 0, 2, 3, 4


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="document_assistant.cli",
        description="Ask one question of one company's contracts.",
    )
    parser.add_argument("question", help="the question to ask")
    parser.add_argument("--db", required=True, type=Path, help="the ingested store")
    parser.add_argument("--company", default=None, help="the session's company")
    parser.add_argument("--script", type=Path, default=None, help="a JSON list of scripted replies")
    return parser


def _load_script(path: Path) -> FakeGateway:
    data = json.loads(path.read_text("utf-8"))
    if not isinstance(data, list) or not all(isinstance(item, dict) for item in data):
        raise ValueError("the script must be a JSON list of objects")
    return FakeGateway([GatewayResponse(**item) for item in data])


def _write(stream: object, text: str) -> None:
    stream.write(text + "\n")  # type: ignore[attr-defined]


def _source_lines(result: QueryResult) -> list[str]:
    """One `source:` line per source of the answer, whichever of the three shapes answered."""
    lines = [
        f"source: {s.clause_id} contract={s.contract_id} company={s.company}" for s in result.source
    ]
    lines += [
        f"source: {s.doc_id} company={s.company} fields={','.join(s.field_names)}"
        for s in result.fields_source
    ]
    lines += [
        f"source: {s.doc_id} company={s.company} op={s.op} columns={','.join(s.columns)} rows={s.n}"
        for s in result.computation_source
    ]
    return lines


def main(
    argv: Sequence[str] | None = None,
    *,
    gateway: Gateway | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.company is None:
            raise ValueError("no company")
        scope = CompanyScope(company=args.company)
    except (ValueError, ValidationError):
        _write(sys.stderr, "refused: scope_unreadable")
        return EXIT_REFUSED
    try:
        stores = open_scoped_stores(args.db, scope)
    except SessionRefused as refusal:
        _write(sys.stderr, f"refused: {refusal.reason}")
        return EXIT_REFUSED
    config = load_config()
    if gateway is None:
        if args.script is not None:
            try:
                gateway = _load_script(args.script)
            except (OSError, ValueError, TypeError) as error:
                _write(sys.stderr, f"invalid --script: {type(error).__name__}")
                return EXIT_USAGE
        else:
            gateway = RealGateway(config)
    # The workbooks open only if the question is a computation one (the provider is lazy).
    sheets = sheet_provider(args.db, scope, stores)
    result = run_query(args.question, config, gateway, stores, clock=clock, sheets=sheets)
    if result.outcome == "answered":
        _write(sys.stdout, f"answer: {result.answer}")
        if result.quote is not None:
            _write(sys.stdout, f"quote: {result.quote}")
        for line in _source_lines(result):
            _write(sys.stdout, line)
        return EXIT_ANSWERED
    if result.outcome == "abstained":
        _write(sys.stderr, f"abstained: {result.reason}")
        return EXIT_ABSTAINED
    _write(sys.stderr, f"refused: {result.reason}")
    return EXIT_REFUSED


def _trace_to_stderr() -> None:
    """Send trace events to stderr: stdout is the answer and nothing else."""
    structlog.configure(logger_factory=structlog.PrintLoggerFactory(file=sys.stderr))


if __name__ == "__main__":
    _trace_to_stderr()
    sys.exit(main())
