"""The ingest command: read a corpus directory, write one SQLite db and one report.

    python -m document_assistant.ingest.pipeline --corpus <dir> --db <path> [--report <path>]

No model call is made and none can be: the default gateway is `RealGateway` with the shipped
cap of 0.0, and `--config` is refused (exit 2, before any document is read) unless its
`live_cap_usd` is present and exactly 0. This module never builds a client and never reads the
provider key.

Everything is built at `<name>.partial` and published with `os.link` then `os.unlink`, report
first and db second, so a published `--db` is always a complete database that has its report,
and a file that appears at either path in the meantime is never replaced. A leftover
`<db>.partial*` or `<report>.partial*` (the temp and its `-journal`, `-wal` and `-shm`
sidecars) is refused and named, never removed: it could belong to a run still going.

One state no code can clean: a process killed between the two links leaves the report with no
db. The next run refuses with "exists" and the operator deletes that report. Untested.

Exit codes: 0 ok; 1 an uncaught exception (Python's own); 2 refusal or usage (an existing or
leftover db or report, a missing parent, a missing corpus, an unreadable, cap-less or non-zero
cap config, zero candidate files, a publish collision); 5 unclassified documents; 6 errors.
Precedence: 2, then 6, then 5, then 0. Exits 3 and 4 belong to the query CLI of a later slice.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from document_assistant.config import BudgetUnreadable, load_config
from document_assistant.gateway import (
    Gateway,
    LiveCallsNotApproved,
    RealGateway,
    ReplyUnusable,
)
from document_assistant.ingest.chunk import chunk_contract
from document_assistant.ingest.classify import classify
from document_assistant.ingest.extract import extract_fields
from document_assistant.ingest.parse import (
    ParseError,
    check_receipt_like,
    check_workbook,
    decode_document,
    parse_contract,
)
from document_assistant.records import CompanyScope
from document_assistant.stores import StoreWriter

MAX_FILE_BYTES: int = 1_000_000
REPORT_NAME: str = "ingest_report.json"
EXIT_OK, EXIT_USAGE, EXIT_UNCLASSIFIED, EXIT_ERRORS = 0, 2, 5, 6
PARTIAL_SUFFIX: str = ".partial"

_SUFFIXES = (".txt", ".csv")
_TYPES = ("contract", "invoice", "receipt", "workbook", "other", "unclassified")
_REASONS = {
    LiveCallsNotApproved: "live_calls_not_approved",
    BudgetUnreadable: "budget_unreadable",
    ReplyUnusable: "reply_unusable",
}


def _before_publish(target: Path) -> None:
    """No-op hook called immediately before each publish; tests plant a file at `target`."""


def _new_seen() -> set[tuple[str, str]]:
    """The in-run set of stored `(company, doc_id)` pairs."""
    return set()


class EmptyCorpus(Exception):  # noqa: N818 — reads as the state
    """Discovery found zero candidate files."""


class LiveCapNotZero(Exception):  # noqa: N818 — reads as the state
    """`--config` has a `live_cap_usd` that is not exactly 0."""


class UnclassifiedEntry(BaseModel):
    doc_id: str
    company: str
    path: str
    reason: str


class ErrorEntry(BaseModel):
    path: str
    company: str
    reason: str
    detail: str


class IngestReport(BaseModel):
    counts: dict[str, int]
    by_company: dict[str, dict[str, int]]
    unclassified: list[UnclassifiedEntry]
    errors: list[ErrorEntry]
    skipped_hidden: int

    def to_json(self) -> str:
        return json.dumps(self.model_dump(), sort_keys=True, ensure_ascii=False, indent=1) + "\n"


@dataclass(frozen=True)
class _Candidate:
    company: str
    rel: str  # relative to the corpus directory, forward slashes
    path: Path


def build_gateway(
    config_path: Path | None = None,
    client_factory: Callable[..., Any] | None = None,
) -> Gateway:
    """The gateway for this run. Refuses any config whose cap is missing or not exactly 0."""
    raw: dict[str, Any] | None = None
    if config_path is not None:
        loaded = json.loads(Path(config_path).read_text(encoding="utf-8"))
        if not isinstance(loaded, dict):
            raise ValueError("the config file must hold a JSON object")
        if "live_cap_usd" in loaded:
            cap = loaded["live_cap_usd"]
            if (
                isinstance(cap, bool)
                or not isinstance(cap, int | float)
                or (isinstance(cap, float) and math.isnan(cap))
                or cap != 0
            ):
                raise LiveCapNotZero(f"live_cap_usd is {cap!r}; this command never spends")
        raw = loaded
    return RealGateway(load_config(raw), client_factory)


# --- discovery -------------------------------------------------------------------------------


def _valid_company(name: str) -> bool:
    try:
        return CompanyScope(company=name).company == name
    except ValueError:
        return False


def _discover(corpus_dir: Path) -> tuple[list[_Candidate], list[ErrorEntry], int]:
    candidates: list[_Candidate] = []
    errors: list[ErrorEntry] = []
    hidden = 0

    def error(path: Path, company: str, reason: str, detail: str) -> None:
        rel = path.relative_to(corpus_dir).as_posix()
        errors.append(ErrorEntry(path=rel, company=company, reason=reason, detail=detail))

    def walk(directory: Path, company: str, valid: bool) -> None:
        nonlocal hidden
        for entry in sorted(directory.iterdir(), key=lambda p: p.name):
            if entry.name.startswith("."):
                hidden += 1
            elif entry.is_symlink():
                error(entry, company, "unsupported", "symbolic link")
            elif entry.is_dir():
                walk(entry, company, valid)
            elif not entry.is_file():
                error(entry, company, "unsupported", "not a regular file")
            elif not valid:
                error(entry, company, "invalid_name", "company directory name is not valid")
            elif entry.suffix not in _SUFFIXES:
                error(entry, company, "unsupported", f"unsupported suffix {entry.suffix!r}")
            elif not entry.stem.startswith(f"{company}-"):
                error(entry, company, "invalid_name", f"file name does not start with {company}-")
            else:
                rel = entry.relative_to(corpus_dir).as_posix()
                candidates.append(_Candidate(company, rel, entry))

    for entry in sorted(corpus_dir.iterdir(), key=lambda p: p.name):
        if entry.name.startswith("."):
            hidden += 1
        elif entry.is_symlink():
            error(entry, "", "unsupported", "symbolic link")
        elif entry.is_dir():
            valid = _valid_company(entry.name)
            before = len(errors) + len(candidates)
            walk(entry, entry.name, valid)
            if not valid and len(errors) + len(candidates) == before:
                error(entry, entry.name, "invalid_name", "company directory name is not valid")
        else:
            error(entry, "", "unsupported", "file directly under the corpus directory")
    candidates.sort(key=lambda c: c.rel)
    return candidates, errors, hidden


# --- refusals --------------------------------------------------------------------------------


def _refuse_existing(target: Path) -> None:
    """Raise `FileExistsError` naming the target or any `<target>.partial*` leftover."""
    found: list[str] = []
    if target.exists() or target.is_symlink():
        found.append(str(target))
    if target.parent.is_dir():
        prefix = target.name + PARTIAL_SUFFIX
        found.extend(
            str(entry) for entry in sorted(target.parent.iterdir()) if entry.name.startswith(prefix)
        )
    if found:
        raise FileExistsError("already exists (nothing was changed): " + ", ".join(found))


def _remove_temps(*temps: Path) -> None:
    """Delete this run's own temp files and their SQLite sidecars."""
    for temp in temps:
        if not temp.parent.is_dir():
            continue
        for entry in temp.parent.iterdir():
            if entry.name.startswith(temp.name):
                os.unlink(entry)


# --- the run ---------------------------------------------------------------------------------


def _read_text(path: Path) -> str:
    """Decode one file; raise `ParseError`, `UnicodeDecodeError` or `OSError` for the caller."""
    size = path.stat().st_size
    if size == 0:
        raise ParseError("file is empty")
    if size > MAX_FILE_BYTES:
        raise ParseError(f"file is {size} bytes, over the {MAX_FILE_BYTES} limit")
    return decode_document(path.read_bytes())


def _ingest(
    writer: StoreWriter,
    candidates: list[_Candidate],
    gateway: Gateway,
    errors: list[ErrorEntry],
    hidden: int,
) -> IngestReport:
    seen = _new_seen()
    counts = dict.fromkeys(_TYPES, 0)
    chunks = 0
    by_company: dict[str, dict[str, int]] = {}
    unclassified: list[UnclassifiedEntry] = []

    for cand in candidates:
        doc_id = cand.path.stem

        def fail(reason: str, detail: str, cand: _Candidate = cand) -> None:
            errors.append(
                ErrorEntry(path=cand.rel, company=cand.company, reason=reason, detail=detail)
            )

        try:
            text = _read_text(cand.path)
        except (OSError, UnicodeDecodeError, ParseError) as exc:
            fail("unreadable", f"{type(exc).__name__}: {exc}")
            continue

        reason: str | None = None
        try:
            doc_type = classify(text, cand.path.suffix, gateway).doc_type
        except (LiveCallsNotApproved, BudgetUnreadable, ReplyUnusable) as exc:
            doc_type = "unclassified"
            reason = _REASONS[type(exc)]

        parsed = None
        try:
            if doc_type == "contract":
                parsed = parse_contract(text)
                if parsed.contract_id != doc_id:
                    raise ParseError("contract id does not match the file name")
            elif doc_type in ("invoice", "receipt"):
                try:
                    check_receipt_like(text)
                except ParseError:
                    # Narrow branch: a `Total:` last line that fails the shape check is stored
                    # with low-confidence fields; any other file stays an ingest error.
                    if not text.rstrip("\n").split("\n")[-1].startswith("Total:"):
                        raise
            elif doc_type == "workbook":
                check_workbook(text)
        except ParseError as exc:
            fail("unreadable", f"ParseError: {exc}")
            continue

        key = (cand.company, doc_id)
        if key in seen:
            fail("duplicate", "duplicate doc_id")
            continue
        seen.add(key)

        # An IntegrityError here would be a bug; it is not caught.
        writer.add_document(
            company=cand.company,
            doc_id=doc_id,
            doc_type=doc_type,
            path=cand.rel,
            raw_text=text,
            counterparty=parsed.counterparty if parsed else None,
            unclassified_reason=reason,
        )
        if doc_type in ("invoice", "receipt"):
            for fv in extract_fields(doc_type, text):
                writer.add_field(
                    company=cand.company,
                    doc_id=doc_id,
                    name=fv.name,
                    value=fv.value,
                    raw=fv.raw,
                    confidence=fv.confidence,
                    low_confidence=fv.low_confidence,
                    extractor_version=fv.extractor_version,
                )
        counts[doc_type] += 1
        bucket = by_company.setdefault(cand.company, {"chunks": 0, "documents": 0})
        bucket["documents"] += 1
        if parsed is not None:
            for record in chunk_contract(parsed):
                writer.add_chunk(
                    company=cand.company,
                    doc_id=doc_id,
                    clause_id=record.clause_id,
                    ordinal=record.ordinal,
                    counterparty=record.counterparty,
                    title=record.title,
                    text=record.text,
                )
                chunks += 1
                bucket["chunks"] += 1
        if reason is not None:
            unclassified.append(
                UnclassifiedEntry(doc_id=doc_id, company=cand.company, path=cand.rel, reason=reason)
            )

    unclassified.sort(key=lambda e: (e.company, e.path))
    errors.sort(key=lambda e: (e.company, e.path))
    return IngestReport(
        counts={
            **counts,
            "documents": sum(counts.values()),
            "chunks": chunks,
            "errors": len(errors),
        },
        by_company=by_company,
        unclassified=unclassified,
        errors=errors,
        skipped_hidden=hidden,
    )


def run_ingest(
    corpus_dir: Path,
    db_path: Path,
    *,
    gateway: Gateway,
    report_path: Path | None = None,
) -> IngestReport:
    corpus_dir, db_path = Path(corpus_dir), Path(db_path)
    _refuse_existing(db_path)
    if report_path is not None:
        report_path = Path(report_path)
        _refuse_existing(report_path)

    candidates, errors, hidden = _discover(corpus_dir)
    if not candidates:
        raise EmptyCorpus(f"no candidate files under {corpus_dir}")

    db_tmp = db_path.with_name(db_path.name + PARTIAL_SUFFIX)
    report_tmp = (
        report_path.with_name(report_path.name + PARTIAL_SUFFIX)
        if report_path is not None
        else None
    )

    writer = StoreWriter(db_tmp)  # a FileExistsError here is not ours to clean up
    try:
        with writer:
            report = _ingest(writer, candidates, gateway, errors, hidden)
    except BaseException:
        _remove_temps(db_tmp)
        raise

    report_linked = db_linked = False
    try:
        if report_path is not None and report_tmp is not None:
            with report_tmp.open("x", encoding="utf-8") as handle:
                handle.write(report.to_json())
            _before_publish(report_path)
            os.link(report_tmp, report_path)
            report_linked = True
            os.unlink(report_tmp)
        _before_publish(db_path)
        os.link(db_tmp, db_path)
        db_linked = True
        os.unlink(db_tmp)
    except FileExistsError as exc:
        # A file appeared at the target: it is untouched, this run's temps are left and named.
        withdrawn = ""
        if report_linked and not db_linked and report_path is not None:
            os.unlink(report_path)
            # Say so: this was the only copy of the run's report (its temp is already gone).
            withdrawn = f"; the report this run published at {report_path} was removed"
        left = [str(p) for p in (db_tmp, report_tmp) if p is not None and p.exists()]
        raise FileExistsError(
            f"a file appeared at {exc.filename2 or exc.filename} during publish and was not "
            f"replaced; temp files left in place: {', '.join(left)}{withdrawn}"
        ) from exc
    except BaseException as exc:
        if db_linked:
            raise OSError(
                f"the db and report are published and complete; temp left in place: {db_tmp}"
            ) from exc
        if report_linked and report_path is not None:
            os.unlink(report_path)
        _remove_temps(*(p for p in (db_tmp, report_tmp) if p is not None))
        raise
    return report


def exit_code(report: IngestReport, *, accept_unclassified: bool, accept_errors: bool) -> int:
    if report.errors and not accept_errors:
        return EXIT_ERRORS
    if report.unclassified and not accept_unclassified:
        return EXIT_UNCLASSIFIED
    return EXIT_OK


def _refuse(message: str) -> int:
    sys.stderr.write(" ".join(message.split()) + "\n")
    return EXIT_USAGE


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m document_assistant.ingest.pipeline")
    parser.add_argument("--corpus", required=True, type=Path)
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--report", type=Path, default=None)
    parser.add_argument("--config", type=Path, default=None)
    parser.add_argument("--accept-unclassified", action="store_true")
    parser.add_argument("--accept-errors", action="store_true")
    args = parser.parse_args(argv)

    corpus: Path = args.corpus
    db: Path = args.db
    report_path: Path = args.report if args.report is not None else db.parent / REPORT_NAME
    if not corpus.is_dir():
        return _refuse(f"corpus directory not found: {corpus}")
    for label, target in (("db", db), ("report", report_path)):
        try:
            _refuse_existing(target)
        except FileExistsError as exc:
            return _refuse(f"--{label}: {exc}")
        if not target.parent.is_dir():
            return _refuse(f"--{label}: parent directory does not exist: {target.parent}")

    try:
        gateway = build_gateway(args.config)
    except (OSError, ValueError, BudgetUnreadable, LiveCapNotZero) as exc:
        return _refuse(f"--config refused: {type(exc).__name__}: {exc}")

    try:
        report = run_ingest(corpus, db, gateway=gateway, report_path=report_path)
    except (EmptyCorpus, FileExistsError) as exc:
        return _refuse(str(exc))

    sys.stdout.write(
        f"ingested {report.counts['documents']} documents ({report.counts['chunks']} chunks), "
        f"{report.counts['unclassified']} unclassified, {report.counts['errors']} errors -> {db}\n"
    )
    return exit_code(
        report,
        accept_unclassified=args.accept_unclassified,
        accept_errors=args.accept_errors,
    )


if __name__ == "__main__":
    raise SystemExit(main())
