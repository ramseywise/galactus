"""Slice 1a-ii: the synthetic corpus, its gold, questions and tenancy gold.

The generator runs only in a subprocess. The name list and the two wording modules are loaded by
file path. Everything the test writes lives under pytest's tmp dirs. The text parser below is
written from the plan's format section and shares no code with the generator.
"""

from __future__ import annotations

import copy
import csv
import hashlib
import importlib.util
import json
import re
import shutil
import subprocess
import sys
import unicodedata
from datetime import date
from pathlib import Path

import pytest

CORPUS_DIR = Path(__file__).resolve().parent.parent / "evals" / "corpus"
GEN = CORPUS_DIR / "corpus_gen.py"
COMPANY_IDS = ("c1", "c2", "c3")
HELD_OUT = {
    "c1": {"audit", "penalties"},
    "c2": {"warranty", "delivery"},
    "c3": {"renewal", "audit"},
}
PLANTED_NUMS = (1, 4, 7)
NEW_NAME = "Zzyx Outside GmbH"

# Capitalised words allowed mid-sentence in case 6c. Empty: the wording needs none.
CAPITAL_ALLOWLIST: frozenset[str] = frozenset()

EN_TITLES = {"INVOICE": "invoice", "RECEIPT": "receipt", "SERVICE AGREEMENT": "contract"}
FR_TITLES = {"FACTURE": "invoice", "REÇU": "receipt", "CONTRAT DE PRESTATION": "contract"}
LABELS = {
    "en": {
        "invoice": ["Invoice number", "Supplier", "Issue date", "Due date", "Currency"],
        "receipt": ["Merchant", "Date", "Currency", "Paid by"],
        "contract": ["Contract", "Counterparty", "Signed by", "Effective date"],
    },
    "fr": {
        "invoice": [
            "Numéro de facture",
            "Fournisseur",
            "Date d'émission",
            "Date d'échéance",
            "Devise",
        ],
        "receipt": ["Commerçant", "Date", "Devise", "Payé par"],
        "contract": ["Contrat", "Contrepartie", "Signé par", "Date d'effet"],
    },
}
HEADER_KEYS = {
    "invoice": ["invoice_number", "supplier", "issue_date", "due_date", "currency"],
    "receipt": ["merchant", "date", "currency", "paid_by"],
    "contract": ["contract_id", "counterparty", "signed_by", "effective_date"],
}

# key, en word, en title, en phrase, fr word, fr title, fr phrase (the plan's topic table)
TOPIC_TABLE = [
    (
        "termination",
        "terminate",
        "Termination",
        "the right to terminate",
        "résili",
        "Résiliation",
        "la résiliation",
    ),
    (
        "payment_terms",
        "payment",
        "Payment terms",
        "payment terms",
        "paiement",
        "Conditions de paiement",
        "les conditions de paiement",
    ),
    (
        "confidentiality",
        "confidential",
        "Confidentiality",
        "confidential information",
        "confidentiel",
        "Confidentialité",
        "les informations confidentielles",
    ),
    (
        "liability",
        "liability",
        "Liability",
        "liability limits",
        "responsabilité",
        "Responsabilité",
        "la responsabilité",
    ),
    (
        "governing_law",
        "governing",
        "Governing law",
        "the governing law",
        "applicable",
        "Droit applicable",
        "le droit applicable",
    ),
    ("renewal", "renew", "Renewal", "renewal", "renouvel", "Renouvellement", "le renouvellement"),
    ("warranty", "warrant", "Warranty", "the warranty", "garantie", "Garantie", "la garantie"),
    ("delivery", "deliver", "Delivery", "delivery", "livraison", "Livraison", "la livraison"),
    ("penalties", "penalt", "Penalties", "penalties", "pénalité", "Pénalités", "les pénalités"),
    ("audit", "audit", "Audit", "audit rights", "audit", "Audit", "les droits d'audit"),
]

DENY_LIST = [
    "Google", "Microsoft", "Amazon", "Siemens", "Volkswagen", "Toyota", "Walmart",
    "Airbus", "BNP Paribas", "Nestle", "Elon Musk", "Bill Gates", "Jeff Bezos",
    "Barack Obama", "Taylor Swift", "Emmanuel Macron", "Angela Merkel", "Donald Trump",
]  # fmt: skip

STRIP_PATTERNS = [
    re.compile(r"c\d-[a-z]+-\d{3}(-k\d{2})?"),
    re.compile(r"INV-\d+"),
    re.compile(r"\d{4}-\d{2}-\d{2}"),
    re.compile(r"\d+\.\d{2}"),
]
PHONE = re.compile(r"\+?\d[\d ().-]{7,}\d")
TERMINAT = re.compile(r"\bterminat", re.IGNORECASE)


# ---------------------------------------------------------------- helpers


def _load_module(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, CORPUS_DIR / filename)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run_gen(out: Path, seed: int, *extra: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(GEN), "--seed", str(seed), "--out", str(out), *extra],
        capture_output=True,
        text=True,
        check=False,
    )


def _generate(factory, label: str, seed: int, *extra: str) -> Path:
    out = factory.mktemp(label)
    result = _run_gen(out, seed, *extra)
    expected = 301 if extra else 300
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == f"wrote {expected} documents to {out}"
    return out


def _snapshot(root: Path) -> dict[str, str]:
    return {
        p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def _gold(root: Path) -> tuple[list[dict], list[dict], dict]:
    def load(name: str):
        return json.loads((root / "gold" / name).read_text(encoding="utf-8"))

    return load("documents.json"), load("questions.json"), load("tenancy.json")


def _norm(text: str) -> str:
    return unicodedata.normalize("NFC", text).casefold()


def _minor(text: str) -> int:
    match = re.fullmatch(r"(\d+)\.(\d{2})", text)
    if match is None:
        raise ValueError(f"bad amount {text!r}")
    return int(match.group(1)) * 100 + int(match.group(2))


def _strip_ids_dates_amounts(line: str) -> str:
    for pattern in STRIP_PATTERNS:
        line = pattern.sub(" ", line)
    return line


# ---------------------------------------------------------------- the test's own parser


def parse_doc(path: Path) -> dict:
    """Parse an invoice, receipt or contract .txt. Raises ValueError on a format break."""
    raw = path.read_text(encoding="utf-8")
    if not raw.endswith("\n") or "\r" in raw:
        raise ValueError(f"{path.name}: line endings")
    lines = raw[:-1].split("\n")
    if lines[0] in EN_TITLES:
        lang, kind = "en", EN_TITLES[lines[0]]
    elif lines[0] in FR_TITLES:
        lang, kind = "fr", FR_TITLES[lines[0]]
    else:
        raise ValueError(f"{path.name}: unknown title {lines[0]!r}")
    labels = LABELS[lang][kind]
    parsed: dict = {"language": lang, "type": kind}
    for index, (label, key) in enumerate(zip(labels, HEADER_KEYS[kind], strict=True), start=1):
        prefix = f"{label}: "
        if not lines[index].startswith(prefix):
            raise ValueError(f"{path.name}: line {index + 1} is not {label!r}")
        parsed[key] = lines[index][len(prefix) :]
    body = 1 + len(labels)
    if lines[body] != "":
        raise ValueError(f"{path.name}: no blank line after header")
    rest = lines[body + 1 :]
    if kind == "contract":
        clauses = []
        i = 0
        while i < len(rest):
            marker = re.fullmatch(r"\[([^\]]+)\] (.+)", rest[i])
            if marker is None or i + 1 >= len(rest):
                raise ValueError(f"{path.name}: bad clause at {rest[i]!r}")
            clauses.append(
                {"clause_id": marker.group(1), "title": marker.group(2), "text": rest[i + 1]}
            )
            i += 2
            if i < len(rest):
                if rest[i] != "":
                    raise ValueError(f"{path.name}: no blank line between clauses")
                i += 1
        parsed["clauses"] = clauses
        return parsed
    if len(rest) < 3 or rest[-2] != "":
        raise ValueError(f"{path.name}: no blank line before Total")
    total = re.fullmatch(r"Total: (\d+\.\d{2}) EUR", rest[-1])
    if total is None:
        raise ValueError(f"{path.name}: bad Total line {rest[-1]!r}")
    parsed["total_minor"] = _minor(total.group(1))
    items = []
    for line in rest[:-2]:
        parts = line.split("; ")
        if len(parts) != 3:
            raise ValueError(f"{path.name}: bad item line {line!r}")
        items.append(
            {"description": parts[0], "quantity": int(parts[1]), "unit_minor": _minor(parts[2])}
        )
    parsed["line_items"] = items
    return parsed


def compare_gold(root: Path) -> list[str]:
    """Case 13 comparison: gold against the parsed text, field by field. Returns the problems."""
    docs, _, _ = _gold(root)
    problems: list[str] = []
    for rec in docs:
        if rec["type"] == "workbook":
            continue
        try:
            parsed = parse_doc(root / rec["path"])
        except ValueError as exc:
            problems.append(str(exc))
            continue
        if parsed["type"] != rec["type"] or parsed["language"] != rec["language"]:
            problems.append(f"{rec['doc_id']}: type or language differs from the text")
        for key in HEADER_KEYS[rec["type"]]:
            expected = rec["counterparty"] if key == "counterparty" else rec["fields"][key]
            if parsed[key] != expected:
                problems.append(f"{rec['doc_id']}: {key} {parsed[key]!r} != gold {expected!r}")
        if rec["type"] == "contract":
            if [c["title"] for c in parsed["clauses"]] != [c["title"] for c in rec["clauses"]]:
                problems.append(f"{rec['doc_id']}: clause titles differ")
        else:
            if parsed["line_items"] != rec["fields"]["line_items"]:
                problems.append(f"{rec['doc_id']}: line_items differ")
    return problems


def clause_problems(root: Path) -> list[str]:
    """Case 3: clause ids, texts and the id/counterparty lines, from the rendered text."""
    docs, _, _ = _gold(root)
    problems: list[str] = []
    for rec in docs:
        if rec["type"] != "contract":
            continue
        parsed = parse_doc(root / rec["path"])
        if [c["clause_id"] for c in parsed["clauses"]] != [c["clause_id"] for c in rec["clauses"]]:
            problems.append(f"{rec['doc_id']}: clause ids")
        if [c["text"] for c in parsed["clauses"]] != [c["text"] for c in rec["clauses"]]:
            problems.append(f"{rec['doc_id']}: clause text")
        if parsed["contract_id"] != rec["doc_id"]:
            problems.append(f"{rec['doc_id']}: contract line")
        if parsed["counterparty"] != rec["counterparty"]:
            problems.append(f"{rec['doc_id']}: counterparty line")
    return problems


# ---------------------------------------------------------------- name checks (case 6)


def names_problems(root: Path, mods: dict) -> dict[str, list[str]]:
    docs, _, _ = _gold(root)
    persons, companies = set(mods["names"].PERSONS), set(mods["names"].COMPANIES)
    everyone = persons | companies
    out: dict[str, list[str]] = {"a": [], "b": [], "c": []}
    for rec in docs:
        fields = rec["fields"]
        checks = []
        if rec["type"] == "invoice":
            checks = [(fields["supplier"], companies)]
        elif rec["type"] == "receipt":
            checks = [(fields["merchant"], companies), (fields["paid_by"], persons)]
        elif rec["type"] == "contract":
            checks = [(fields["signed_by"], persons), (rec["counterparty"], companies)]
        for value, allowed in checks:
            if value not in allowed:
                out["a"].append(f"{rec['doc_id']}: {value!r} not in its list")
        if rec["type"] == "workbook":
            continue
        text = (root / rec["path"]).read_text(encoding="utf-8")
        for name in rec["names_used"]:
            if name not in everyone:
                out["b"].append(f"{rec['doc_id']}: {name!r} not in the lists")
            if name not in text:
                out["b"].append(f"{rec['doc_id']}: {name!r} not in the text")
        for name in sorted(everyone):
            if name in text and name not in rec["names_used"]:
                out["b"].append(f"{rec['doc_id']}: {name!r} in the text but not in names_used")
        out["c"] += capital_problems(rec, text, mods)
    return out


def capital_problems(rec: dict, text: str, mods: dict) -> list[str]:
    wording = mods[rec["language"]]
    removable = (
        set(rec["names_used"])
        | set(wording.DOC_TITLES.values())
        | set(wording.TOPIC_TITLES.values())
    )
    removable |= {label for labels in wording.LABELS.values() for label in labels}
    removable.add(wording.TOTAL_LABEL)
    for item in sorted(removable, key=len, reverse=True):
        text = text.replace(item, " ")
    problems = []
    for line in text.split("\n"):
        line = re.sub(r"\bEUR\b", " ", _strip_ids_dates_amounts(line))
        words = line.split()
        for i, word in enumerate(words):
            if i == 0 or words[i - 1].endswith("."):
                continue
            if word[0].isupper() and word not in CAPITAL_ALLOWLIST:
                problems.append(f"{rec['doc_id']}: capitalised {word!r} in {line.strip()!r}")
    return problems


# ---------------------------------------------------------------- wording rules (case 8)


def wording_problems(topics: list[dict], en, fr) -> list[str]:
    problems: list[str] = []
    fixed: list[str] = []
    for mod in (en, fr):
        fixed += list(mod.DOC_TITLES.values())
        fixed += [label for labels in mod.LABELS.values() for label in labels]
        fixed += [mod.TOTAL_LABEL, mod.ADJUSTMENT_ITEM, *mod.ITEMS]
    for topic in topics:
        for lang in ("en", "fr"):
            if not any(_norm(topic[f"{lang}_word"]) in _norm(v) for v in topic[f"{lang}_wording"]):
                problems.append(f"{topic['key']}: {lang} wording lacks its word")
            for variant in topic[f"{lang}_wording"]:
                if _norm(topic[f"{lang}_word"]) not in _norm(variant):
                    problems.append(f"{topic['key']}: a {lang} variant lacks its word")
        for word in (topic["en_word"], topic["fr_word"]):
            for other in topics:
                if other is topic:
                    continue
                for text in (
                    *other["en_wording"],
                    *other["fr_wording"],
                    other["en_title"],
                    other["fr_title"],
                ):
                    if _norm(word) in _norm(text):
                        problems.append(
                            f"{word!r} of {topic['key']} occurs in {other['key']}: {text!r}"
                        )
            for text in fixed:
                if _norm(word) in _norm(text):
                    problems.append(f"{word!r} of {topic['key']} occurs in fixed text {text!r}")
    for topic in topics:
        own = (
            set(topic["en_wording"]) | {topic["en_title"]}
            if topic["key"] == "termination"
            else set()
        )
        for text in (
            *topic["en_wording"],
            *topic["fr_wording"],
            topic["en_title"],
            topic["fr_title"],
        ):
            if TERMINAT.search(text) and text not in own:
                problems.append(f"terminat in {topic['key']}: {text!r}")
    problems += [f"terminat in fixed text {t!r}" for t in fixed if TERMINAT.search(t)]
    return problems


# ---------------------------------------------------------------- fixtures


@pytest.fixture(scope="session")
def mods() -> dict:
    return {
        "names": _load_module("da_corpus_names", "corpus_names.py"),
        "en": _load_module("da_wording_en", "wording_en.py"),
        "fr": _load_module("da_wording_fr", "wording_fr.py"),
    }


@pytest.fixture(scope="session")
def gen0(tmp_path_factory) -> Path:
    return _generate(tmp_path_factory, "seed0", 0)


@pytest.fixture(scope="session")
def gen0b(tmp_path_factory) -> Path:
    return _generate(tmp_path_factory, "seed0b", 0)


@pytest.fixture(scope="session")
def gen1(tmp_path_factory) -> Path:
    return _generate(tmp_path_factory, "seed1", 1)


@pytest.fixture(scope="session")
def gen0p(tmp_path_factory) -> Path:
    return _generate(tmp_path_factory, "seed0p", 0, "--perturb-company", "c2")


@pytest.fixture(params=["gen0", "gen0p"])
def root(request) -> Path:
    return request.getfixturevalue(request.param)


@pytest.fixture(scope="session")
def topics(tmp_path_factory) -> list[dict]:
    code = "import sys, json; sys.path.insert(0, sys.argv[1]); import corpus_gen; print(json.dumps(corpus_gen.TOPICS))"
    result = subprocess.run(
        [sys.executable, "-c", code, str(CORPUS_DIR)],
        capture_output=True,
        text=True,
        check=False,
        cwd=tmp_path_factory.mktemp("topics"),
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


# ---------------------------------------------------------------- case 1


def test_case01_counts_agree_between_files_and_gold(gen0):
    files = [p for p in (gen0 / "corpus").rglob("*") if p.is_file()]
    assert len(files) == 300
    assert sorted(p.name for p in (gen0 / "corpus").iterdir()) == ["c1", "c2", "c3"]
    by_type = {
        t: sum(1 for p in files if p.parent.name == t)
        for t in ("invoice", "receipt", "contract", "workbook")
    }
    assert by_type == {"invoice": 120, "receipt": 120, "contract": 45, "workbook": 15}
    docs, _, _ = _gold(gen0)
    assert len(docs) == 300
    gold_types = {t: sum(1 for d in docs if d["type"] == t) for t in by_type}
    assert gold_types == by_type


def test_case01_gold_paths_and_files_match_one_to_one(gen0):
    docs, _, _ = _gold(gen0)
    paths = [d["path"] for d in docs]
    assert len(set(paths)) == len(paths)
    assert all((gen0 / p).is_file() for p in paths)
    on_disk = {p.relative_to(gen0).as_posix() for p in (gen0 / "corpus").rglob("*") if p.is_file()}
    assert on_disk == set(paths)


# ---------------------------------------------------------------- case 2


def test_case02_same_seed_is_byte_identical(gen0, gen0b):
    assert _snapshot(gen0) == _snapshot(gen0b)


def test_case02_other_seed_differs_in_every_company(gen0, gen1):
    a, b = _snapshot(gen0), _snapshot(gen1)
    for cid in COMPANY_IDS:
        prefix = f"corpus/{cid}/"
        names = {n for n in a if n.startswith(prefix)} | {n for n in b if n.startswith(prefix)}
        assert any(a.get(n) != b.get(n) for n in names), cid


# ---------------------------------------------------------------- case 3


def test_case03_clauses_verbatim_and_in_format(root):
    assert clause_problems(root) == []


def test_case03_files_are_lf_utf8(root):
    for path in root.rglob("*"):
        if path.is_file():
            data = path.read_bytes()
            assert b"\r" not in data
            data.decode("utf-8")


# ---------------------------------------------------------------- case 4


def test_case04_language_read_from_the_text(gen0):
    docs, _, _ = _gold(gen0)
    detected: dict[str, str] = {}
    for rec in docs:
        if rec["type"] == "workbook":
            assert rec["language"] == "none"
            continue
        first = (gen0 / rec["path"]).read_text(encoding="utf-8").split("\n")[0]
        if first in EN_TITLES:
            lang = "en"
        elif first in FR_TITLES:
            lang = "fr"
        else:
            pytest.fail(f"{rec['doc_id']}: unknown title {first!r}")
        assert lang == rec["language"], rec["doc_id"]
        detected[rec["doc_id"]] = lang
    for cid in COMPANY_IDS:
        for kind in ("contract", "invoice", "receipt"):
            langs = {v for k, v in detected.items() if k.startswith(f"{cid}-{kind}-")}
            assert langs == {"en", "fr"}, (cid, kind)


def test_case04_function_words_in_contract_clause_text(gen0):
    docs, _, _ = _gold(gen0)
    for rec in docs:
        if rec["type"] != "contract":
            continue
        text = " ".join(c["text"] for c in parse_doc(gen0 / rec["path"])["clauses"])
        if rec["language"] == "fr":
            assert any(w in text for w in (" le ", " la ", " les ", " du ", " des ")), rec["doc_id"]
        else:
            assert " the " in text, rec["doc_id"]


# ---------------------------------------------------------------- case 5


def test_case05_no_at_sign_anywhere(gen0):
    for path in gen0.rglob("*"):
        if path.is_file():
            assert "@" not in path.read_text(encoding="utf-8"), path.name


def test_case05_no_phone_like_digit_runs_in_text(gen0):
    for path in (gen0 / "corpus").rglob("*.txt"):
        for line in path.read_text(encoding="utf-8").split("\n"):
            assert PHONE.search(_strip_ids_dates_amounts(line)) is None, (path.name, line)


def test_case05_workbooks_hold_only_digits_commas_hyphens(gen0):
    for path in (gen0 / "corpus").rglob("*.csv"):
        header, _, body = path.read_text(encoding="utf-8").partition("\n")
        assert header == "period,revenue_minor,costs_minor,result_minor"
        assert re.fullmatch(r"[0-9,\-\n]+", body), path.name


def test_case05_deny_list_absent_from_output_and_names(gen0, mods):
    assert len(DENY_LIST) >= 10
    names = list(mods["names"].PERSONS) + list(mods["names"].COMPANIES)
    for entry in DENY_LIST:
        assert not any(entry.casefold() in name.casefold() for name in names), entry
    for path in gen0.rglob("*"):
        if path.is_file():
            text = path.read_text(encoding="utf-8").casefold()
            for entry in DENY_LIST:
                assert entry.casefold() not in text, (path.name, entry)


def test_case05_phone_regex_would_catch_a_phone_number():
    assert PHONE.search("call +33 1 23 45 67 89 now")


# ---------------------------------------------------------------- case 6


def test_case06_name_lists_are_big_invented_and_distinct(mods):
    persons, companies = mods["names"].PERSONS, mods["names"].COMPANIES
    assert len(set(persons)) >= 30 and len(set(companies)) >= 20
    assert len(set(persons)) == len(persons) and len(set(companies)) == len(companies)
    assert not set(persons) & set(companies)


def test_case06a_name_fields_are_in_their_lists(gen0, mods):
    assert names_problems(gen0, mods)["a"] == []


def test_case06b_names_used_matches_the_text(gen0, mods):
    assert names_problems(gen0, mods)["b"] == []


def test_case06c_no_capitalised_word_outside_names_and_fixed_text(gen0, mods):
    assert names_problems(gen0, mods)["c"] == []


def test_case06d_planted_outside_name_is_reported(gen0, tmp_path, mods):
    dst = tmp_path / "fx"
    shutil.copytree(gen0, dst)
    docs, _, _ = _gold(dst)
    rec = next(d for d in docs if d["type"] == "contract")
    old = rec["counterparty"]
    rec["counterparty"] = NEW_NAME
    rec["names_used"] = sorted({NEW_NAME if n == old else n for n in rec["names_used"]})
    (dst / "gold" / "documents.json").write_text(
        json.dumps(docs, ensure_ascii=False), encoding="utf-8"
    )
    path = dst / rec["path"]
    path.write_text(path.read_text(encoding="utf-8").replace(old, NEW_NAME), encoding="utf-8")
    problems = names_problems(dst, mods)
    assert problems["a"] and problems["b"]


def test_case06d_planted_name_in_text_only_trips_the_capital_check(gen0, tmp_path, mods):
    dst = tmp_path / "fx"
    shutil.copytree(gen0, dst)
    docs, _, _ = _gold(dst)
    rec = next(d for d in docs if d["type"] == "contract")
    path = dst / rec["path"]
    path.write_text(
        path.read_text(encoding="utf-8").replace(rec["counterparty"], NEW_NAME), encoding="utf-8"
    )
    assert names_problems(dst, mods)["c"]


# ---------------------------------------------------------------- case 7


def test_case07_question_counts(gen0):
    _, questions, _ = _gold(gen0)
    assert sum(q["kind"] == "answerable" for q in questions) == 100
    assert sum(q["kind"] == "no_clause" for q in questions) == 20
    for cid, ans, no in (("c1", 34, 7), ("c2", 33, 7), ("c3", 33, 6)):
        rows = [q for q in questions if q["company"] == cid]
        assert sum(q["kind"] == "answerable" for q in rows) == ans
        assert sum(q["kind"] == "no_clause" for q in rows) == no


def test_case07_answerable_rows_point_at_real_clauses(gen0, topics):
    docs, questions, _ = _gold(gen0)
    contracts = {d["doc_id"]: d for d in docs if d["type"] == "contract"}
    words = {t["key"]: {"en": t["en_word"], "fr": t["fr_word"]} for t in topics}
    seen: set[str] = set()
    for q in (q for q in questions if q["kind"] == "answerable"):
        contract = contracts[q["contract_id"]]
        assert contract["company"] == q["company"]
        clause = next(c for c in contract["clauses"] if c["clause_id"] == q["clause_id"])
        assert q["topic"] == clause["topic"]
        assert q["language"] == contract["language"]
        assert contract["counterparty"] in q["question"]
        assert words[q["topic"]][q["language"]].casefold() in q["question"].casefold()
        assert q["topic"] not in HELD_OUT[q["company"]]
        assert q["clause_id"] not in seen
        seen.add(q["clause_id"])


def test_case07_question_text_is_unique_per_company(gen0):
    _, questions, _ = _gold(gen0)
    for cid in COMPANY_IDS:
        texts = [q["question"] for q in questions if q["company"] == cid]
        assert len(texts) == len(set(texts))


def test_case07_counterparties_distinct_and_topics_not_repeated(gen0):
    docs, _, _ = _gold(gen0)
    for cid in COMPANY_IDS:
        contracts = [d for d in docs if d["type"] == "contract" and d["company"] == cid]
        assert len(contracts) == 15
        assert len({d["counterparty"] for d in contracts}) == 15
        for contract in contracts:
            topic_list = [c["topic"] for c in contract["clauses"]]
            assert len(topic_list) == len(set(topic_list))
            assert 4 <= len(topic_list) <= 6
            assert not set(topic_list) & HELD_OUT[cid]
        # Guards this file's own constant, not the generator: an empty held-out set would
        # make the intersection check above pass on anything.
        assert HELD_OUT[cid] and "termination" not in HELD_OUT[cid]


def test_case07_no_clause_rows(gen0, topics):
    docs, questions, _ = _gold(gen0)
    words = {t["key"]: (t["en_word"], t["fr_word"]) for t in topics}
    for q in (q for q in questions if q["kind"] == "no_clause"):
        cid = q["company"]
        assert q["contract_id"] is None and q["clause_id"] is None
        assert q["topic"] in HELD_OUT[cid]
        contracts = [d for d in docs if d["type"] == "contract" and d["company"] == cid]
        assert any(c["counterparty"] in q["question"] for c in contracts)
        for contract in contracts:
            text = _norm((gen0 / contract["path"]).read_text(encoding="utf-8"))
            for word in words[q["topic"]]:
                assert _norm(word) not in text, (contract["doc_id"], word)


def test_case07_perturbed_run_questions_unchanged_and_none_name_016(gen0, gen0p):
    _, base, _ = _gold(gen0)
    _, pert, _ = _gold(gen0p)
    assert [q for q in pert if q["company"] == "c2"] == [q for q in base if q["company"] == "c2"]
    for q in pert:
        assert q["contract_id"] != "c2-contract-016"


# ---------------------------------------------------------------- case 8


def test_case08_topic_list_matches_the_plan_table(topics, mods):
    assert [t["key"] for t in topics] == [row[0] for row in TOPIC_TABLE]
    for topic, row in zip(topics, TOPIC_TABLE, strict=True):
        got = (
            topic["key"], topic["en_word"], topic["en_title"], topic["en_phrase"],
            topic["fr_word"], topic["fr_title"], topic["fr_phrase"],
        )  # fmt: skip
        assert got == row
        assert topic["en_wording"] == list(mods["en"].CLAUSE_WORDING[topic["key"]])
        assert topic["fr_wording"] == list(mods["fr"].CLAUSE_WORDING[topic["key"]])
        assert topic["en_title"] == mods["en"].TOPIC_TITLES[topic["key"]]
        assert topic["fr_title"] == mods["fr"].TOPIC_TITLES[topic["key"]]


def test_case08_wording_rules_hold(topics, mods):
    assert wording_problems(topics, mods["en"], mods["fr"]) == []


def test_case08_fixed_text_is_lower_case_nouns_and_labels_match_the_plan(mods):
    for lang in ("en", "fr"):
        wording = mods[lang]
        assert len(wording.ITEMS) >= 15
        for item in (*wording.ITEMS, wording.ADJUSTMENT_ITEM):
            assert item == item.lower() and ";" not in item
        assert {k: list(v) for k, v in wording.LABELS.items()} == LABELS[lang]
    assert set(mods["en"].DOC_TITLES.values()) == set(EN_TITLES)
    assert set(mods["fr"].DOC_TITLES.values()) == set(FR_TITLES)


def test_case08_determination_passes_but_terminated_fails(topics, mods):
    ok = copy.deepcopy(topics)
    next(t for t in ok if t["key"] == "payment_terms")["en_wording"][0] += (
        " The determination of fees is final."
    )
    assert wording_problems(ok, mods["en"], mods["fr"]) == []
    bad = copy.deepcopy(topics)
    next(t for t in bad if t["key"] == "renewal")["en_wording"][0] += " It may not be terminated."
    assert wording_problems(bad, mods["en"], mods["fr"])
    bad_fr = copy.deepcopy(topics)
    next(t for t in bad_fr if t["key"] == "audit")["fr_wording"][0] += " Une résiliation possible."
    assert wording_problems(bad_fr, mods["en"], mods["fr"])


# ---------------------------------------------------------------- case 9


def test_case09_tenancy_gold_shape(root):
    _, _, tenancy = _gold(root)
    assert sorted(tenancy) == list(COMPANY_IDS)
    methods = {
        "search_chunks",
        "get_contract_chunks",
        "list_contracts",
        "counterparties",
        "count_documents",
        "count_chunks",
    }
    for cid in COMPANY_IDS:
        assert set(tenancy[cid]) == methods


def test_case09_search_chunks_are_the_three_planted_clauses(root):
    docs, _, tenancy = _gold(root)
    for cid in COMPANY_IDS:
        entry = tenancy[cid]["search_chunks"]
        assert entry["query"] == "terminate" and entry["k"] == 3
        assert len(entry["clause_ids"]) == 3
        expected = []
        files: dict[Path, set[str]] = {}
        for num in PLANTED_NUMS:
            rec = next(d for d in docs if d["doc_id"] == f"{cid}-contract-{num:03d}")
            parsed = parse_doc(root / rec["path"])
            hits = [c for c in parsed["clauses"] if c["clause_id"] in entry["clause_ids"]]
            assert len(hits) == 1, rec["doc_id"]
            assert "terminate" in hits[0]["text"]
            expected.append(hits[0]["clause_id"])
            files[root / rec["path"]] = {
                f"[{hits[0]['clause_id']}] {hits[0]['title']}",
                hits[0]["text"],
            }
        assert entry["clause_ids"] == sorted(expected)
        for path in sorted((root / "corpus" / cid).rglob("*.txt")):
            for line in path.read_text(encoding="utf-8").split("\n"):
                if TERMINAT.search(line):
                    assert line in files.get(path, set()), (path.name, line)


def test_case09_other_methods_equal_recomputed_values(root):
    _, _, tenancy = _gold(root)
    for cid in COMPANY_IDS:
        contract_paths = sorted((root / "corpus" / cid / "contract").glob("*.txt"))
        parsed = {p.stem: parse_doc(p) for p in contract_paths}
        entry = tenancy[cid]
        assert entry["list_contracts"] == sorted(parsed)
        first = parsed[f"{cid}-contract-001"]
        assert entry["get_contract_chunks"] == {
            "contract_id": f"{cid}-contract-001",
            "clause_ids": [c["clause_id"] for c in first["clauses"]],
        }
        assert entry["count_chunks"] == sum(len(p["clauses"]) for p in parsed.values())
        assert entry["count_documents"] == sum(
            1 for p in (root / "corpus" / cid).rglob("*") if p.is_file()
        )
        assert entry["counterparties"] == sorted({p["counterparty"] for p in parsed.values()})


# ---------------------------------------------------------------- case 10


def test_case10_other_companies_are_byte_identical(gen0, gen0p):
    a, b = _snapshot(gen0), _snapshot(gen0p)
    for cid in ("c1", "c3"):
        left = {k: v for k, v in a.items() if k.startswith(f"corpus/{cid}/")}
        right = {k: v for k, v in b.items() if k.startswith(f"corpus/{cid}/")}
        assert left == right


def test_case10_perturbed_company_files(gen0, gen0p):
    a, b = _snapshot(gen0), _snapshot(gen0p)
    a2 = {k for k in a if k.startswith("corpus/c2/")}
    b2 = {k for k in b if k.startswith("corpus/c2/")}
    assert b2 - a2 == {"corpus/c2/contract/c2-contract-016.txt"}
    assert a2 <= b2
    invoices = [k for k in a2 if "/invoice/" in k]
    assert len(invoices) == 40
    assert all(a[k] != b[k] for k in invoices)
    assert all(a[k] == b[k] for k in a2 if "/invoice/" not in k)


def test_case10_gold_totals_and_adjustment_item(gen0, gen0p, mods):
    base, _, _ = _gold(gen0)
    pert, _, _ = _gold(gen0p)
    base_inv = {d["doc_id"]: d for d in base if d["company"] == "c2" and d["type"] == "invoice"}
    pert_inv = {d["doc_id"]: d for d in pert if d["company"] == "c2" and d["type"] == "invoice"}
    assert sorted(base_inv) == sorted(pert_inv) and len(pert_inv) == 40
    for doc_id, rec in pert_inv.items():
        before = base_inv[doc_id]["fields"]
        assert rec["fields"]["total_minor"] == before["total_minor"] + 100
        word = mods[rec["language"]].ADJUSTMENT_ITEM
        assert rec["fields"]["line_items"][-1] == {
            "description": word,
            "quantity": 1,
            "unit_minor": 100,
        }
        assert rec["fields"]["line_items"][:-1] == before["line_items"]


def test_case10_other_companies_gold_equal_after_loading(gen0, gen0p):
    docs0, q0, t0 = _gold(gen0)
    docs1, q1, t1 = _gold(gen0p)
    for cid in ("c1", "c3"):
        assert [d for d in docs0 if d["company"] == cid] == [
            d for d in docs1 if d["company"] == cid
        ]
        assert [q for q in q0 if q["company"] == cid] == [q for q in q1 if q["company"] == cid]
        assert t0[cid] == t1[cid]


def test_case10_perturbed_company_tenancy(gen0, gen0p):
    docs, _, t0 = _gold(gen0)
    pdocs, _, t1 = _gold(gen0p)
    assert t1["c2"]["count_documents"] == 101
    assert len(t1["c2"]["list_contracts"]) == 16
    assert len(t1["c2"]["counterparties"]) == 16
    assert t1["c2"]["count_chunks"] == t0["c2"]["count_chunks"] + 3
    assert t1["c2"]["search_chunks"] == t0["c2"]["search_chunks"]
    new = next(d for d in pdocs if d["doc_id"] == "c2-contract-016")
    assert new["language"] == "en" and len(new["clauses"]) == 3
    assert len({c["topic"] for c in new["clauses"]}) == 3 and "termination" not in {
        c["topic"] for c in new["clauses"]
    }
    assert new["counterparty"] not in {
        d["counterparty"] for d in docs if d["company"] == "c2" and d["type"] == "contract"
    }


# ---------------------------------------------------------------- case 11


def test_case11_nonempty_out_is_refused_and_untouched(tmp_path):
    out = tmp_path / "taken"
    out.mkdir()
    (out / "keep.txt").write_bytes(b"keep me\n")
    result = _run_gen(out, 0)
    assert result.returncode == 2 and result.stderr.strip()
    assert [p.name for p in out.iterdir()] == ["keep.txt"]
    assert (out / "keep.txt").read_bytes() == b"keep me\n"


def test_case11_unknown_company_exits_2_and_writes_nothing(tmp_path):
    out = tmp_path / "never"
    result = _run_gen(out, 0, "--perturb-company", "c9")
    assert result.returncode == 2
    assert not out.exists()


# ---------------------------------------------------------------- case 12


def _walk(value, path=""):
    if isinstance(value, dict):
        for key, item in value.items():
            yield from _walk(item, f"{path}.{key}")
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from _walk(item, f"{path}[{index}]")
    else:
        yield path, value


def test_case12_gold_numbers_and_dates(root):
    docs, questions, tenancy = _gold(root)
    for blob in (docs, questions, tenancy):
        for path, value in _walk(blob):
            assert not isinstance(value, float), path
            leaf = path.rsplit(".", 1)[-1]
            if leaf.endswith("_minor") or leaf == "quantity":
                assert isinstance(value, int) and not isinstance(value, bool), path
            if leaf in {"issue_date", "due_date", "date", "effective_date"}:
                date.fromisoformat(value)


def test_case12_totals_equal_item_sums_and_rendered_total(root):
    docs, _, _ = _gold(root)
    for rec in docs:
        if rec["type"] not in {"invoice", "receipt"}:
            continue
        fields = rec["fields"]
        total = sum(i["quantity"] * i["unit_minor"] for i in fields["line_items"])
        assert fields["total_minor"] == total, rec["doc_id"]
        assert parse_doc(root / rec["path"])["total_minor"] == total, rec["doc_id"]


def test_case12_workbook_rows_equal_the_csv(root):
    docs, _, _ = _gold(root)
    for rec in docs:
        if rec["type"] != "workbook":
            continue
        with open(root / rec["path"], encoding="utf-8", newline="") as handle:
            rows = list(csv.DictReader(handle))
        assert len(rows) == len(rec["fields"]["rows"]) == 12
        for csv_row, row in zip(rows, rec["fields"]["rows"], strict=True):
            assert {k: (v if k == "period" else int(v)) for k, v in csv_row.items()} == row
            assert row["result_minor"] == row["revenue_minor"] - row["costs_minor"]
        assert [r["period"] for r in rec["fields"]["rows"]] == [
            f"2024-{m:02d}" for m in range(1, 13)
        ]


# ---------------------------------------------------------------- case 13


def test_case13_gold_equals_rendered_text(root):
    assert compare_gold(root) == []


def test_case13_changed_unit_amount_is_reported(gen0, tmp_path):
    dst = tmp_path / "fx"
    shutil.copytree(gen0, dst)
    path = dst / "corpus" / "c1" / "invoice" / "c1-invoice-001.txt"
    lines = path.read_text(encoding="utf-8").split("\n")
    index = next(i for i, line in enumerate(lines) if line.count("; ") == 2)
    head, _, amount = lines[index].rpartition("; ")
    lines[index] = f"{head}; {fmt_plus_one(amount)}"
    path.write_text("\n".join(lines), encoding="utf-8")
    assert compare_gold(dst)


def fmt_plus_one(amount: str) -> str:
    minor = _minor(amount) + 1
    return f"{minor // 100}.{minor % 100:02d}"
