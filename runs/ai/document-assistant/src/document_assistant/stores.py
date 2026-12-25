"""The stores: a SQLite writer for ingest and a tenant-scoped read handle for everything else.

Layer 5. Imports `records` only; nothing from `ingest`, which sits above it.

Tenant scope (repo contract 3, `agent-safety.md` section 4): the company comes from a
`CompanyScope`, never from a method argument. `ScopedStores` has eight public methods, none of
which takes a company, holds no connection, cursor or path a caller can reach by name, and
reads only through a closure that adds `WHERE company = ?` to every fixed statement. Python
cannot make a handle private: `Stores._for_scope`, `_scoped_stores` and `_make_runner` take the
tenant as an argument, so the one barrier is a static scan of `src/` (a test), and the
closure's cells stay readable to anyone who inspects `__closure__`. That limit is stated, not
hidden.

A store that cannot be read refuses (repo contract 6): a missing file, a file that is not
SQLite, a wrong schema version, a missing table or a database without its completion marker
raises `StoreUnreadable`; a scope that cannot be read raises `ScopeUnreadable`. Nothing is
created or altered by a refusal.

The embedder is a deterministic stand-in: hashed token counts, no model, no randomness. It is
not claimed to rank a natural question well; slice 1b measures that.
"""

from __future__ import annotations

import contextlib
import hashlib
import math
import re
import shutil
import sqlite3
import struct
import tempfile
import unicodedata
import weakref
from collections import Counter
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NamedTuple

import structlog
from pydantic import BaseModel, ConfigDict

from document_assistant.records import CompanyScope

__all__ = [
    "DOC_TYPES",
    "EMBED_DIM",
    "FIELD_NAMES",
    "MAX_FIELD_DOCS",
    "MAX_K",
    "SCHEMA_VERSION",
    "STOPWORDS",
    "STOPWORDS_EN",
    "STOPWORDS_FR",
    "STOPWORDS_LEGAL",
    "Chunk",
    "DocRef",
    "FieldRow",
    "FindResult",
    "ScopeUnreadable",
    "ScopedSheets",
    "ScopedStores",
    "SheetRow",
    "SheetSource",
    "SheetTable",
    "SheetsRefused",
    "StoreUnreadable",
    "StoreWriter",
    "Stores",
    "build_sheets",
    "check_store",
    "chunk_embedding_text",
    "cosine",
    "decode_vector",
    "embed",
    "encode_vector",
    "lexical_score",
    "tokenise",
]

SCHEMA_VERSION: int = 2
EMBED_DIM: int = 1024
MAX_K: int = 50
MAX_FIELD_DOCS: int = 10
FIELD_NAMES: tuple[str, ...] = (
    "supplier",
    "merchant",
    "total_minor",
    "currency",
    "issue_date",
    "due_date",
    "date",
    "invoice_number",
    "paid_by",
)
DOC_TYPES: tuple[str, ...] = (
    "contract",
    "invoice",
    "receipt",
    "workbook",
    "other",
    "unclassified",
)

_DATE_FIELD = {"invoice": "issue_date", "receipt": "date"}
_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_VECTOR_BYTES = EMBED_DIM * 2
_COUNT_CAP = 65535
_MARKER_KEY = "ingest_complete"

STOPWORDS_EN: frozenset[str] = frozenset(
    [
        "a",
        "an",
        "and",
        "any",
        "are",
        "as",
        "at",
        "be",
        "been",
        "between",
        "by",
        "contract",
        "did",
        "do",
        "does",
        "each",
        "for",
        "from",
        "if",
        "in",
        "is",
        "it",
        "its",
        "may",
        "no",
        "not",
        "of",
        "on",
        "or",
        "per",
        "say",
        "says",
        "shall",
        "such",
        "that",
        "the",
        "their",
        "then",
        "there",
        "these",
        "they",
        "this",
        "those",
        "to",
        "under",
        "was",
        "were",
        "what",
        "which",
        "who",
        "whom",
        "will",
        "with",
        "about",
    ]
)
STOPWORDS_FR: frozenset[str] = frozenset(
    [
        "a",
        "au",
        "aux",
        "avec",
        "ce",
        "ces",
        "cette",
        "contrat",
        "d",
        "de",
        "des",
        "du",
        "elle",
        "en",
        "est",
        "et",
        "il",
        "l",
        "la",
        "le",
        "les",
        "ne",
        "n",
        "ou",
        "par",
        "pas",
        "pour",
        "prévoit",
        "qu",
        "que",
        "qui",
        "quoi",
        "s",
        "sa",
        "se",
        "ses",
        "son",
        "sont",
        "sujet",
        "sur",
        "un",
        "une",
        "dans",
        "à",
        "être",
    ]
)
STOPWORDS_LEGAL: frozenset[str] = frozenset(
    ["ltd", "gmbh", "sas", "sarl", "sa", "srl", "bv", "ab", "ag", "sl"]
)
STOPWORDS: frozenset[str] = STOPWORDS_EN | STOPWORDS_FR | STOPWORDS_LEGAL

SCHEMA = """
CREATE TABLE documents (
  company TEXT NOT NULL CHECK (length(trim(company)) > 0),
  doc_id TEXT NOT NULL,
  type TEXT NOT NULL CHECK (type IN
    ('contract','invoice','receipt','workbook','other','unclassified')),
  path TEXT NOT NULL,
  raw_text TEXT NOT NULL,
  counterparty TEXT,
  unclassified_reason TEXT CHECK (unclassified_reason IS NULL OR unclassified_reason IN
    ('live_calls_not_approved','budget_unreadable','reply_unusable')),
  PRIMARY KEY (company, doc_id),
  CHECK ((type = 'contract') = (counterparty IS NOT NULL)),
  CHECK ((type = 'unclassified') = (unclassified_reason IS NOT NULL))
);
CREATE TABLE chunks (
  company TEXT NOT NULL CHECK (length(trim(company)) > 0),
  clause_id TEXT NOT NULL,
  doc_id TEXT NOT NULL,
  ordinal INTEGER NOT NULL CHECK (ordinal >= 1),
  counterparty TEXT NOT NULL,
  title TEXT NOT NULL,
  text TEXT NOT NULL,
  vector BLOB NOT NULL CHECK (length(vector) = 2048),
  PRIMARY KEY (company, clause_id),
  UNIQUE (company, doc_id, ordinal),
  FOREIGN KEY (company, doc_id) REFERENCES documents (company, doc_id)
);
CREATE TABLE meta (
  key TEXT NOT NULL PRIMARY KEY,
  value TEXT NOT NULL
);
CREATE TABLE fields (
  company TEXT NOT NULL CHECK (length(trim(company)) > 0),
  doc_id TEXT NOT NULL,
  name TEXT NOT NULL,
  value TEXT,
  raw TEXT,
  confidence REAL NOT NULL CHECK (confidence BETWEEN 0 AND 1),
  low_confidence INTEGER NOT NULL CHECK (low_confidence IN (0, 1)),
  extractor_version TEXT NOT NULL,
  PRIMARY KEY (company, doc_id, name),
  FOREIGN KEY (company, doc_id) REFERENCES documents (company, doc_id),
  CHECK ((low_confidence = 1) = (value IS NULL)),
  CHECK ((low_confidence = 1) = (confidence < 0.9))
);
CREATE INDEX idx_documents_company_type ON documents (company, type, doc_id);
PRAGMA user_version = 2;
"""

_INSERT_DOCUMENT = (
    "INSERT INTO documents (company, doc_id, type, path, raw_text, counterparty, "
    "unclassified_reason) VALUES (?, ?, ?, ?, ?, ?, ?)"
)
_INSERT_CHUNK = (
    "INSERT INTO chunks (company, clause_id, doc_id, ordinal, counterparty, title, text, vector) "
    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
)
_INSERT_FIELD = (
    "INSERT INTO fields (company, doc_id, name, value, raw, confidence, low_confidence, "
    "extractor_version) VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
)
_INSERT_MARKER = "INSERT INTO meta (key, value) VALUES ('ingest_complete', '1')"
_SELECT_DOC_TYPE = "SELECT type FROM documents WHERE company = ? AND doc_id = ?"

# The only SQL a read handle can run. Every statement that reads a company table filters by it.
_STATEMENTS: dict[str, str] = {
    "count_documents": "SELECT COUNT(*) FROM documents WHERE company = ?",
    "count_chunks": "SELECT COUNT(*) FROM chunks WHERE company = ?",
    "list_contracts": (
        "SELECT doc_id FROM documents WHERE company = ? AND type = 'contract' ORDER BY doc_id"
    ),
    "counterparties": (
        "SELECT DISTINCT counterparty FROM documents WHERE company = ? AND type = 'contract'"
    ),
    "contract_chunks": (
        "SELECT clause_id, doc_id, company, counterparty, title, text, ordinal "
        "FROM chunks WHERE company = ? AND doc_id = ? ORDER BY ordinal"
    ),
    "all_chunks": (
        "SELECT clause_id, doc_id, company, counterparty, title, text, ordinal, vector "
        "FROM chunks WHERE company = ? ORDER BY clause_id"
    ),
    "document_ids": "SELECT doc_id FROM documents WHERE company = ? AND type = ? ORDER BY doc_id",
    "date_rows": (
        "SELECT doc_id, value, low_confidence FROM fields "
        "WHERE company = ? AND name = ? ORDER BY doc_id"
    ),
    "field_rows": (
        "SELECT company, doc_id, name, value, confidence, low_confidence FROM fields "
        "WHERE company = ? AND doc_id = ? ORDER BY name"
    ),
    "workbook_docs": (
        "SELECT company, doc_id, raw_text FROM documents "
        "WHERE company = ? AND type = 'workbook' ORDER BY doc_id"
    ),
}


class StoreUnreadable(Exception):  # noqa: N818 — reads as the state, like the gateway errors
    """The db is missing, not SQLite, the wrong version, short a table, or has no marker."""


class ScopeUnreadable(Exception):  # noqa: N818 — reads as the state, like the gateway errors
    """The scope is missing, not a `CompanyScope`, or its company is blank."""


class Chunk(BaseModel):
    """One clause of one contract, as stored."""

    model_config = ConfigDict(frozen=True)

    clause_id: str
    contract_id: str
    company: str
    counterparty: str
    title: str
    text: str
    ordinal: int


@dataclass(frozen=True)
class DocRef:
    """A stored invoice or receipt placed in a period, with the ISO date that placed it."""

    doc_id: str
    date: str


@dataclass(frozen=True)
class FindResult:
    """`in_period` is sorted by (date, doc_id); `unplaced` holds ids with no usable date."""

    in_period: list[DocRef]
    unplaced: list[str]


@dataclass(frozen=True)
class FieldRow:
    doc_id: str
    name: str
    value: str | None
    confidence: float
    low_confidence: bool
    company: str = ""


# --- text, embedding, similarity -------------------------------------------------------------


def tokenise(text: str) -> list[str]:
    """Letters and digit runs, NFC then casefolded; accents kept, order and repeats kept."""
    return re.findall(r"[^\W_]+", unicodedata.normalize("NFC", text).casefold())


def embed(text: str) -> list[int]:
    """Hashed token counts over `EMBED_DIM` buckets; each cell capped at 65535."""
    counts: Counter[int] = Counter()
    for token in tokenise(text):
        digest = hashlib.sha256(token.encode("utf-8")).digest()
        counts[int.from_bytes(digest[:8], "big") % EMBED_DIM] += 1
    vector = [0] * EMBED_DIM
    for index, count in counts.items():
        vector[index] = min(count, _COUNT_CAP)
    return vector


def cosine(a: Sequence[int], b: Sequence[int]) -> float:
    """Dot product over the two Euclidean norms; 0.0 when either norm is 0."""
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(y * y for y in b))
    if norm_a == 0 or norm_b == 0:
        return 0.0
    return sum(x * y for x, y in zip(a, b, strict=True)) / (norm_a * norm_b)


def encode_vector(vector: Sequence[int]) -> bytes:
    """Fixed width, little endian, unsigned 16-bit: 2048 bytes for 1024 cells."""
    return struct.pack(f"<{EMBED_DIM}H", *vector)


def decode_vector(blob: bytes) -> list[int]:
    if len(blob) != _VECTOR_BYTES:
        raise ValueError(f"a vector blob is {_VECTOR_BYTES} bytes, not {len(blob)}")
    return list(struct.unpack(f"<{EMBED_DIM}H", blob))


def chunk_embedding_text(counterparty: str, title: str, text: str) -> str:
    """What a chunk is embedded and matched as. The contract id is not part of it."""
    return f"{counterparty}\n{title}\n{text}"


def lexical_score(query_tokens: Sequence[str], chunk_tokens: Collection[str]) -> int:
    """Distinct non-stopword query tokens matched exactly, or as a prefix (5+ characters)."""
    score = 0
    for token in set(query_tokens) - STOPWORDS:
        if token in chunk_tokens or (
            len(token) >= 5 and any(c.startswith(token) for c in chunk_tokens)
        ):
            score += 1
    return score


# --- store checks ----------------------------------------------------------------------------


def check_store(db_path: Path) -> None:
    """Raise `StoreUnreadable` unless `db_path` is a complete current-version store. Read-only."""
    path = Path(db_path)
    try:
        with contextlib.closing(
            sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
        ) as conn:
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            if version != SCHEMA_VERSION:
                raise StoreUnreadable(
                    f"{path}: schema version {version}, expected {SCHEMA_VERSION}"
                )
            tables = {
                row[0]
                for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
            }
            missing = {"documents", "chunks", "fields", "meta"} - tables
            if missing:
                raise StoreUnreadable(f"{path}: missing table(s) {sorted(missing)}")
            marker = conn.execute("SELECT value FROM meta WHERE key = ?", (_MARKER_KEY,)).fetchone()
            if marker != ("1",):
                raise StoreUnreadable(f"{path}: no completion marker; the ingest did not finish")
    except sqlite3.Error as exc:
        raise StoreUnreadable(f"{path}: not a readable store ({exc})") from exc


# --- the writer ------------------------------------------------------------------------------


class StoreWriter:
    """The only writer; used by `ingest` only. One transaction, a marker row on a clean exit."""

    def __init__(self, db_path: Path) -> None:
        path = Path(db_path)
        path.touch(exist_ok=False)  # FileExistsError if anything is already there
        try:
            self._conn = sqlite3.connect(str(path))
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._conn.executescript(SCHEMA)
        except BaseException:
            with contextlib.suppress(Exception):
                self._conn.close()
            path.unlink(missing_ok=True)
            raise

    def add_document(
        self,
        *,
        company: str,
        doc_id: str,
        doc_type: str,
        path: str,
        raw_text: str,
        counterparty: str | None = None,
        unclassified_reason: str | None = None,
    ) -> None:
        self._conn.execute(
            _INSERT_DOCUMENT,
            (company, doc_id, doc_type, path, raw_text, counterparty, unclassified_reason),
        )

    def add_chunk(
        self,
        *,
        company: str,
        doc_id: str,
        clause_id: str,
        ordinal: int,
        counterparty: str,
        title: str,
        text: str,
    ) -> None:
        row = self._conn.execute(_SELECT_DOC_TYPE, (company, doc_id)).fetchone()
        if row is None or row[0] != "contract":
            raise ValueError(f"{doc_id!r} is not a contract of company {company!r}")
        vector = encode_vector(embed(chunk_embedding_text(counterparty, title, text)))
        self._conn.execute(
            _INSERT_CHUNK,
            (company, clause_id, doc_id, ordinal, counterparty, title, text, vector),
        )

    def add_field(
        self,
        *,
        company: str,
        doc_id: str,
        name: str,
        value: str | None,
        raw: str | None,
        confidence: float,
        low_confidence: bool,
        extractor_version: str,
    ) -> None:
        row = self._conn.execute(_SELECT_DOC_TYPE, (company, doc_id)).fetchone()
        if row is None or row[0] not in ("invoice", "receipt"):
            raise ValueError(f"{doc_id!r} is not an invoice or receipt of company {company!r}")
        self._conn.execute(
            _INSERT_FIELD,
            (
                company,
                doc_id,
                name,
                value,
                raw,
                confidence,
                int(low_confidence),
                extractor_version,
            ),
        )

    def __enter__(self) -> StoreWriter:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        try:
            if exc_type is None:
                self._conn.execute(_INSERT_MARKER)
                self._conn.commit()
            else:
                self._conn.rollback()
        finally:
            self._conn.close()


# --- the read handle -------------------------------------------------------------------------


def _require_scope(scope: Any) -> str:
    if not isinstance(scope, CompanyScope):
        raise ScopeUnreadable("scope is missing or not a CompanyScope")
    company = scope.company
    if not isinstance(company, str) or not company or company != company.strip():
        raise ScopeUnreadable("scope has a blank or padded company")
    return company


def _make_runner(db_path: Path, company: str) -> Callable[..., list[tuple[Any, ...]]]:
    """Close over the path and company; run only the fixed statements, read-only."""
    path = Path(db_path).resolve()

    def _run(name: str, params: tuple[Any, ...] = ()) -> list[tuple[Any, ...]]:
        sql = _STATEMENTS[name]
        with contextlib.closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn:
            return conn.execute(sql, (company, *params)).fetchall()

    return _run


class ScopedStores:
    """A type name for annotations. Built only by `_scoped_stores`; exactly nine public methods."""

    def _require_built(self) -> Callable[..., list[tuple[Any, ...]]]:
        run = getattr(self, "_run", None)
        if not callable(run):
            raise ScopeUnreadable("this handle was not built from a scope")
        return run

    def search_chunks(self, query: str, k: int) -> list[Chunk]:
        run = self._require_built()
        if not isinstance(query, str):
            raise ValueError("query must be a string")
        if isinstance(k, bool) or not isinstance(k, int) or not 1 <= k <= MAX_K:
            raise ValueError(f"k must be an int from 1 to {MAX_K}")
        query_tokens = tokenise(query)
        if not query_tokens:
            return []
        query_vector = embed(query)
        ranked: list[tuple[int, float, str, Chunk]] = []
        for row in run("all_chunks"):
            clause_id, doc_id, company, counterparty, title, text, ordinal, blob = row
            chunk_tokens = set(tokenise(chunk_embedding_text(counterparty, title, text)))
            score = lexical_score(query_tokens, chunk_tokens)
            if score < 1:
                continue
            similarity = round(cosine(query_vector, decode_vector(blob)), 9)
            chunk = Chunk(
                clause_id=clause_id,
                contract_id=doc_id,
                company=company,
                counterparty=counterparty,
                title=title,
                text=text,
                ordinal=ordinal,
            )
            ranked.append((-score, -similarity, clause_id, chunk))
        ranked.sort(key=lambda item: item[:3])
        return [item[3] for item in ranked[:k]]

    def get_contract_chunks(self, contract_id: str) -> list[Chunk]:
        run = self._require_built()
        if not isinstance(contract_id, str) or not contract_id:
            raise ValueError("contract_id must be a non-empty string")
        return [
            Chunk(
                clause_id=clause_id,
                contract_id=doc_id,
                company=company,
                counterparty=counterparty,
                title=title,
                text=text,
                ordinal=ordinal,
            )
            for clause_id, doc_id, company, counterparty, title, text, ordinal in run(
                "contract_chunks", (contract_id,)
            )
        ]

    def list_contracts(self) -> list[str]:
        run = self._require_built()
        return [row[0] for row in run("list_contracts")]

    def counterparties(self) -> list[str]:
        run = self._require_built()
        return sorted({row[0] for row in run("counterparties")})

    def count_documents(self) -> int:
        run = self._require_built()
        return int(run("count_documents")[0][0])

    def count_chunks(self) -> int:
        run = self._require_built()
        return int(run("count_chunks")[0][0])

    def find_documents(self, doc_type: str, date_from: str, date_to: str) -> FindResult:
        run = self._require_built()
        if doc_type not in _DATE_FIELD:
            raise ValueError("doc_type must be 'invoice' or 'receipt'")
        for bound in (date_from, date_to):
            if not isinstance(bound, str) or not _ISO_DATE.match(bound):
                raise ValueError("date bounds must be ISO dates (YYYY-MM-DD)")
        dates: dict[str, str] = {}
        for doc_id, value, low in run("date_rows", (_DATE_FIELD[doc_type],)):
            if not low and isinstance(value, str):
                dates[doc_id] = value
        in_period: list[DocRef] = []
        unplaced: list[str] = []
        for (doc_id,) in run("document_ids", (doc_type,)):
            date = dates.get(doc_id)
            if date is None:
                unplaced.append(doc_id)
            elif date_from <= date <= date_to:
                in_period.append(DocRef(doc_id=doc_id, date=date))
        in_period.sort(key=lambda ref: (ref.date, ref.doc_id))
        return FindResult(in_period=in_period, unplaced=unplaced)

    def get_fields(self, doc_ids: Sequence[str], names: Sequence[str]) -> list[FieldRow]:
        run = self._require_built()
        if isinstance(doc_ids, str) or not isinstance(doc_ids, (list, tuple)):
            raise ValueError("doc_ids must be a list of strings")
        if len(doc_ids) > MAX_FIELD_DOCS:
            raise ValueError(f"at most {MAX_FIELD_DOCS} documents per call")
        if any(not isinstance(d, str) or not d for d in doc_ids):
            raise ValueError("every doc_id must be a non-empty string")
        if isinstance(names, str) or not isinstance(names, (list, tuple)):
            raise ValueError("names must be a list of strings")
        if any(not isinstance(n, str) or n not in FIELD_NAMES for n in names):
            raise ValueError(f"names must come from {list(FIELD_NAMES)}")
        wanted = set(names)
        rows: list[FieldRow] = []
        for doc_id in sorted(set(doc_ids)):
            for company, did, name, value, confidence, low in run("field_rows", (doc_id,)):
                if name in wanted:
                    rows.append(FieldRow(did, name, value, float(confidence), bool(low), company))
        rows.sort(key=lambda r: (r.doc_id, r.name))
        return rows

    def get_workbooks(self) -> list[SheetSource]:
        run = self._require_built()
        return [SheetSource(did, raw, company) for company, did, raw in run("workbook_docs")]


def _scoped_stores(db_path: Path, scope: CompanyScope) -> ScopedStores:
    """Session-internal builder: scope first, then the store check, then the handle."""
    company = _require_scope(scope)
    check_store(db_path)
    handle = object.__new__(ScopedStores)
    handle._run = _make_runner(db_path, company)  # type: ignore[attr-defined]
    return handle


class Stores:
    """The session's factory for a handle. It is not the handle and has no public builder."""

    def __init__(self, db_path: Path) -> None:
        check_store(db_path)
        self._db_path = Path(db_path)

    def _for_scope(self, scope: CompanyScope) -> ScopedStores:
        return _scoped_stores(self._db_path, scope)


# --- sheets: the read-only DuckDB handle over one company's validated workbooks ---------------


@dataclass(frozen=True)
class SheetRow:
    period: str
    revenue_minor: int
    costs_minor: int
    result_minor: int


@dataclass(frozen=True)
class SheetTable:
    doc_id: str
    company: str
    rows: tuple[SheetRow, ...]


class SheetSource(NamedTuple):
    """One stored workbook: `(doc_id, raw_text, company)`."""

    doc_id: str
    raw_text: str
    company: str


class TableInfo(NamedTuple):
    doc_id: str
    row_count: int
    first_period: str
    last_period: str


class Row(NamedTuple):
    period: str
    revenue_minor: int
    costs_minor: int
    result_minor: int


class SheetsRefused(Exception):  # noqa: N818 — reads as the state
    """The sheet handle could not be built: `mixed_company`, `duckdb_unavailable`, `build_failed`."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


_SHEET_STATEMENTS: dict[str, str] = {
    "create": (
        "CREATE TABLE sheet_rows (doc_id VARCHAR NOT NULL, period VARCHAR NOT NULL, "
        "revenue_minor BIGINT NOT NULL, costs_minor BIGINT NOT NULL, "
        "result_minor BIGINT NOT NULL)"
    ),
    "insert": "INSERT INTO sheet_rows VALUES (?, ?, ?, ?, ?)",
    "list_tables": (
        "SELECT doc_id, COUNT(*), MIN(period), MAX(period) FROM sheet_rows "
        "GROUP BY doc_id ORDER BY doc_id"
    ),
    "rows": (
        "SELECT period, revenue_minor, costs_minor, result_minor FROM sheet_rows "
        "WHERE doc_id = ? AND period >= ? AND period <= ? ORDER BY period"
    ),
}


def _drop_sheets(holder: dict[str, Any], directory: Path) -> None:
    conn = holder.pop("conn", None)
    if conn is not None:
        with contextlib.suppress(Exception):
            conn.close()
    shutil.rmtree(directory, ignore_errors=True)


class ScopedSheets:
    """A type name for annotations. Built only by `build_sheets`; two read methods."""

    def _require_built(self) -> Callable[..., list[tuple[Any, ...]]]:
        run = getattr(self, "_run", None)
        if not callable(run):
            raise ScopeUnreadable("this handle was not built from workbooks")
        return run

    def list_tables(self) -> list[TableInfo]:
        run = self._require_built()
        return [TableInfo(d, int(n), lo, hi) for d, n, lo, hi in run("list_tables", ())]

    def rows(self, doc_id: str, lo: str, hi: str) -> list[Row]:
        run = self._require_built()
        return [Row(p, int(a), int(b), int(c)) for p, a, b, c in run("rows", (doc_id, lo, hi))]


def build_sheets(tables: Sequence[SheetTable], *, tmp_root: Path | None = None) -> ScopedSheets:
    """Load validated workbooks into a private, read-only, locked-down DuckDB file."""
    if len({t.company for t in tables}) > 1:
        raise SheetsRefused("mixed_company")
    try:
        import duckdb
    except ImportError as exc:
        raise SheetsRefused("duckdb_unavailable") from exc

    handle = object.__new__(ScopedSheets)
    holder: dict[str, Any] = {}
    directory: Path | None = None
    finalizer: weakref.finalize | None = None
    try:
        directory = Path(tempfile.mkdtemp(prefix="da-sheets-", dir=tmp_root))
        finalizer = weakref.finalize(handle, _drop_sheets, holder, directory)
        db_file = str(directory / "sheets.duckdb")
        writer = duckdb.connect(db_file)
        try:
            writer.execute(_SHEET_STATEMENTS["create"])
            for table in tables:
                for row in table.rows:
                    writer.execute(
                        _SHEET_STATEMENTS["insert"],
                        [
                            table.doc_id,
                            row.period,
                            row.revenue_minor,
                            row.costs_minor,
                            row.result_minor,
                        ],
                    )
        finally:
            writer.close()
        reader = duckdb.connect(db_file, read_only=True)
        holder["conn"] = reader
        reader.execute("SET enable_external_access=false")
        reader.execute("SET lock_configuration=true")
    except BaseException as exc:
        if finalizer is not None:
            finalizer.detach()
        if directory is not None:
            _drop_sheets(holder, directory)
        if isinstance(exc, Exception):
            # The stage prints only the refusal; the cause goes to the log (review SI-005).
            structlog.get_logger(__name__).warning(
                "stores.build_sheets.failed", error=type(exc).__name__
            )
            raise SheetsRefused("build_failed") from exc
        raise

    def _run(name: str, params: Sequence[Any]) -> list[tuple[Any, ...]]:
        return list(holder["conn"].execute(_SHEET_STATEMENTS[name], list(params)).fetchall())

    handle._run = _run  # type: ignore[attr-defined]
    return handle
