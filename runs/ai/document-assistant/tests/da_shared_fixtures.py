"""Session fixtures shared by the ingest and tenancy tests (a plugin, not a conftest).

A file named `conftest.py` here collides with the other runs' `conftest` module when the whole
repository is collected in one session (`from conftest import ...` in the knowledge-graph tests
resolves to whichever loaded first), so the three test files load this module with
`pytest_plugins` and ask for `_offline` through `pytestmark`.

No generated file is tracked and nothing is written inside the repository: the generator runs
in a subprocess into pytest's temp directories, and each ingest gets its own directory. The
default client factory is replaced for every test and for the session fixtures, so no test can
reach the network.
"""

from __future__ import annotations

import json
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from document_assistant import gateway as gateway_module
from document_assistant.ingest import pipeline

DA_ROOT = Path(__file__).resolve().parents[1]
GENERATOR = DA_ROOT / "evals" / "corpus" / "corpus_gen.py"


def _no_network(*args: Any, **kwargs: Any) -> Any:
    raise AssertionError("no network in tests")


@dataclass(frozen=True)
class Ingested:
    db: Path
    report_path: Path
    report: dict[str, Any]
    exit_code: int


@pytest.fixture
def _offline(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gateway_module, "_default_client_factory", _no_network)


def _generate(out: Path, *extra: str) -> Path:
    result = subprocess.run(
        [sys.executable, str(GENERATOR), "--seed", "0", "--out", str(out), *extra],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "wrote" in result.stdout
    return out


@pytest.fixture(scope="session")
def corpus_seed0(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return _generate(tmp_path_factory.mktemp("corpus_seed0"))


@pytest.fixture(scope="session")
def corpus_perturbed_c2(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return _generate(tmp_path_factory.mktemp("corpus_perturbed"), "--perturb-company", "c2")


def _ingest(out: Path, workdir: Path) -> Ingested:
    db = workdir / "da.sqlite"
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(gateway_module, "_default_client_factory", _no_network)
        code = pipeline.main(["--corpus", str(out / "corpus"), "--db", str(db)])
    report_path = workdir / pipeline.REPORT_NAME
    return Ingested(db, report_path, json.loads(report_path.read_text("utf-8")), code)


@pytest.fixture(scope="session")
def ingested_seed0(corpus_seed0: Path, tmp_path_factory: pytest.TempPathFactory) -> Ingested:
    return _ingest(corpus_seed0, tmp_path_factory.mktemp("ingested_seed0"))


@pytest.fixture(scope="session")
def ingested_perturbed(
    corpus_perturbed_c2: Path, tmp_path_factory: pytest.TempPathFactory
) -> Ingested:
    return _ingest(corpus_perturbed_c2, tmp_path_factory.mktemp("ingested_perturbed"))
